"""Budget-aware incremental edition orchestration; no source or publication gates bypassed."""
from __future__ import annotations
from collections import Counter
from copy import deepcopy
from .generation_cache import CACHE_MISS, cache_hash, normalize_cache_url
from .assignment_pipeline import (run_assignment_editor, run_assignment_writer, run_assignment_card_batch,
                                  _same_source_story, _hard_rejected_indexes)
from .article_quality import publication_quality, defer_protected_material_update_quality_failure
from .publication_surface import surface_errors
from .model_usage import GenerationStageStop


def _evidence(source):
    return str(source.get("article_text") or source.get("summary") or "").strip()


def _copy_key(category,source,hero):
    return cache_hash({"version":"story-copy-v1","category":category,"hero":bool(hero),
        "title":source.get("title") or "", "url":normalize_cache_url(source.get("link") or source.get("source_url")),
        "published":source.get("published") or "", "quality":source.get("source_quality") or "",
        "text":_evidence(source),"context":source.get("canonical_context") or {},
        "update":source.get("pre_generation_material_update_canonical_slug") or "",
        "decision":source.get("semantic_material_update_decision") or {},
        "novel_facts":source.get("material_update_novel_facts") or []})


def _source_from_item(item):
    return {"title":item.get("source_title"),"link":item.get("link"),"published":item.get("source_published_raw"),
            "source_quality":item.get("source_quality"),"article_text":item.get("article_text"),
            "summary":item.get("source_summary"),"canonical_context":item.get("canonical_context")}


class StoryCopyCache:
    def __init__(self, cache):
        self.cache=cache
        self.stats=Counter()

    def seed_legacy_categories(self):
        # Paid output from the failed workflow was saved in the category cache.
        # Import only independently revalidated ordinary drafts; require exact
        # source fingerprint on lookup and never seed a protected transaction.
        for key in list(self.cache.payload.get("categories",{})):
            value=self.cache.get("categories",key)
            if value is CACHE_MISS or not isinstance(value,dict):continue
            data=value.get("data") or value
            category=data.get("category_key")
            if not category:continue
            for hero,item in [(True,data.get("hero")),*[(False,x) for x in data.get("cards",[])]]:
                if not isinstance(item,dict) or item.get("pre_generation_material_update"):continue
                source=_source_from_item(item)
                if not source.get("link") or not source.get("published"):continue
                if not publication_quality(item,hero=hero)[0] or surface_errors(item,category,hero=hero):continue
                self.cache.put("story_copy",_copy_key(category,source,hero),item,ttl_seconds=48*3600)
                self.stats["legacy_seeded"]+=1

    def lookup(self,category,source,assignment,hero):
        key=_copy_key(category,source,hero)
        item=self.cache.get("story_copy",key)
        if item is CACHE_MISS or not isinstance(item,dict):return None
        item=deepcopy(item)
        item["source_index"]=int(assignment["source_index"])
        item["urgency_score"]=int(assignment.get("urgency_score") or 5)
        item["assignment_angle"]=assignment.get("angle","")
        # Cached writing cannot override today's source identity or gate result.
        if not publication_quality(item,hero=hero)[0] or surface_errors(item,category,hero=hero):
            self.cache.delete("story_copy",key,"quality");return None
        self.stats["reused"]+=1
        return item

    def store(self,category,source,item,hero):
        if publication_quality(item,hero=hero)[0] and not surface_errors(item,category,hero=hero):
            self.cache.put("story_copy",_copy_key(category,source,hero),item,ttl_seconds=48*3600)
            self.stats["stored"]+=1

    def write(self,client,*,category_key,category_label,source,assignment,hero,timeout_seconds=90):
        prior=self.lookup(category_key,source,assignment,hero)
        if prior is not None:return prior
        item=run_assignment_writer(client,category_key=category_key,category_label=category_label,
              source=source,assignment=assignment,hero=hero,timeout_seconds=timeout_seconds)
        self.store(category_key,source,item,hero)
        self.stats["single_writes"]+=1
        return item


def _source_stamp(row):
    from .front_page_hero import parse_publication_timestamp
    stamp=parse_publication_timestamp(row.get("published") or row.get("source_published_raw"))
    return stamp.timestamp() if stamp else 0


def _unchanged_published_source(row,prior):
    # Exact-source comparison only. A changed source, even at the same URL,
    # must still be eligible for the existing material-update checks.
    if not prior or prior.get("_archive_recovery") or prior.get("source_quality")=="canonical_archive":
        return False
    old=_source_from_item(prior)
    return bool(normalize_cache_url(row.get("link")) and
        normalize_cache_url(row.get("link"))==normalize_cache_url(old.get("link"))
        and row.get("title")==old.get("title") and row.get("published")==old.get("published")
        and _evidence(row)==_evidence(old))


def select_incremental_sources(client,cache,key,label,rows,*,previous=None):
    if not rows:return []
    prior=previous or {}
    published=[prior.get("hero") or {},*list(prior.get("cards") or [])]
    # Previously published, unchanged articles are carried by rolling inventory.
    # Do not pay the assignment editor to select them again.
    rows=[r for r in rows if not any(_unchanged_published_source(r,p) for p in published)]
    unique=[];seen=set()
    from .source_recovery import publisher_balanced_rows
    # First select the latest usable evidence; keep publisher balance within
    # the fresh cohort, not at the expense of a new story.
    from datetime import datetime,timezone
    cutoff=datetime.now(timezone.utc).timestamp()-24*3600
    recent=sorted((r for r in rows if _source_stamp(r)>=cutoff),key=_source_stamp,reverse=True)
    older=sorted((r for r in rows if _source_stamp(r)<cutoff),key=_source_stamp,reverse=True)
    ordered=publisher_balanced_rows(recent,8)+publisher_balanced_rows(older,max(0,8-len(recent)))
    for row in ordered:
        url=normalize_cache_url(row.get("link"))
        title=" ".join(str(row.get("title") or "").casefold().split())
        if not url or ("url",url) in seen or ("title",title) in seen:continue
        seen.update({("url",url),("title",title)})
        unique.append(row)
        if len(unique)>=8:break
    if not unique:return []
    fingerprint=cache_hash({"v":"incremental-plan-v2-fresh","category":key,
        "sources":[_copy_key(key,s,False) for s in unique]})
    plan=cache.get("assignment_plans",fingerprint)
    if plan is CACHE_MISS:
        plan=run_assignment_editor(client,key,label,unique,card_count=3)
        cache.put("assignment_plans",fingerprint,plan,ttl_seconds=6*3600)
    rejected=_hard_rejected_indexes(plan)
    selected=[];used=set()
    for assignment in [plan.get("hero"),*plan.get("cards",[])]:
        if not isinstance(assignment,dict):continue
        try:index=int(assignment.get("source_index"))
        except (TypeError,ValueError):continue
        if index in rejected or index in used or not 1<=index<=len(unique):continue
        source=unique[index-1]
        if any(_same_source_story(source,x) for x in selected):continue
        source=dict(source);source["_plain_assignment"]=dict(assignment)
        selected.append(source);used.add(index)
        if len(selected)>=4:break
    return selected


def plan_for_selected_sources(sources):
    choices=[]
    for index,source in enumerate(sources,1):
        choice=dict(source.get("_plain_assignment") or {})
        choice["source_index"]=index
        choice.setdefault("angle",source.get("title",""));choice.setdefault("urgency_score",5)
        choices.append(choice)
    return {"hero":choices[0],"cards":choices[1:],"rejected":[]} if choices else None


def fill_incremental_cards(client,copy_cache,category,sources,*,phase,tracker,reserve,target,max_new=2):
    key=category["category_key"];label=category["category_label"]
    cards=category.setdefault("cards",[])
    hidden=category.setdefault("protected_material_update_commits",[])
    hero=category.get("hero") or {}
    completed={normalize_cache_url(x.get("link")) for x in [hero,*cards,*hidden] if x.get("link")}
    pending=[]
    for i,source in enumerate(sources,1):
        url=normalize_cache_url(source.get("link"))
        if not url or url in completed:continue
        if any(_same_source_story(source,_source_from_item(x)) for x in [hero,*cards,*hidden]):continue
        assignment=dict(source.get("_plain_assignment") or {});assignment["source_index"]=i
        protected=bool(source.get("pre_generation_material_update"))
        if phase=="protected":
            if not protected:continue
            # A selected validated update must never be silently dropped.
            # Spend on its write, reserving terminal publication funds.
            with tracker.stage_budget(reserve=reserve):
                item=copy_cache.write(client,category_key=key,category_label=label,source=source,assignment=assignment,hero=False)
            if item.get("publication_quality_ok") and not surface_errors(item,key,hero=False):
                cards.append(item);completed.add(url)
            elif defer_protected_material_update_quality_failure(item,item.get("publication_quality_reasons",[]),guard="incremental_protected_card"):
                hidden.append(item);completed.add(url)
            else:raise RuntimeError("Selected validated material update failed card quality")
        elif protected:continue
        elif phase=="reuse":
            item=copy_cache.lookup(key,source,assignment,False)
            if item is not None:
                cards.append(item);completed.add(url)
        elif phase=="new" and not source.get("canonical_context"):
            pending.append((source,assignment))
    if phase!="new" or not pending:return
    # No quota chasing. At most two new ordinary blurbs per section per run.
    pending=pending[:max(0,min(max_new,2,5-len(cards)))]
    if not pending:return
    try:
        with tracker.stage_budget(reserve=reserve,target=target):
            output=run_assignment_card_batch(client,category_key=key,category_label=label,assignments=pending)
        copy_cache.stats["card_batches"]+=1
        for source,assignment in pending:
            item=output.get(int(assignment["source_index"]))
            if item and item.get("publication_quality_ok") and not surface_errors(item,key,hero=False):
                copy_cache.store(key,source,item,False);cards.append(item)
    except GenerationStageStop as exc:
        print(f"  {label}: optional new blurbs deferred ({exc})")
        copy_cache.stats["optional_batches_deferred"]+=1
    except Exception as exc:
        print(f"  {label}: invalid optional batch withheld ({exc})")


def carry_previous_cards(categories,previous,source_pool,archive,*,fresh):
    by_key={x.get("category_key"):x for x in previous if isinstance(x,dict)}
    for category in categories:
        key=category["category_key"];cards=category.setdefault("cards",[])
        current=[category["hero"],*cards]
        for item in (by_key.get(key) or {}).get("cards",[]):
            if len(cards)>=8:break
            if not isinstance(item,dict) or item.get("pre_generation_material_update"):continue
            if not fresh(item,archive) or not publication_quality(item,hero=False)[0] or surface_errors(item,key,hero=False):continue
            src=_source_from_item(item)
            if not src.get("link"):continue
            if any(_same_source_story(src,_source_from_item(x)) for x in current):continue
            # A changed exact URL or competing current version must be considered
            # by the editor, not silently replaced by yesterday's wording.
            conflict=False
            for row in source_pool.get(key,[]):
                if _same_source_story(src,row) and _copy_key(key,src,False)!=_copy_key(key,row,False):
                    conflict=True;break
            if conflict:continue
            clone=deepcopy(item);cards.append(clone);current.append(clone)


def _retention_identity(item):
    import re
    return {("url",normalize_cache_url(item.get("link"))),
            ("title",re.sub(r"[^a-z0-9]+"," ",str(item.get("headline") or "").casefold()).strip()),
            ("story",str(item.get("story_id") or "")),("event",str(item.get("event_key") or "")),
            ("slug",str(item.get("_archived_slug") or item.get("pre_generation_material_update_canonical_slug") or ""))} - {("url",""),("title",""),("story",""),("event",""),("slug","")}


def rolling_inventory(categories,previous,archive,*,age,archive_items,compact,format_date,target_cards=5,final=False):
    """Retain verified stories and evict the oldest when replacement arrives.

    Only candidates from current validated generation, a successful previous
    edition, or the permanent canonical archive can enter this inventory.
    Previous cards retain original publication timestamps. No quota filler
    may use a rejected, undated, future, withdrawn or duplicate story.
    """
    prior={c.get("category_key"):c for c in previous if isinstance(c,dict)}
    withdrawn=set()
    for row in archive:
        if row.get("withdrawn") or row.get("ranking_eligible") is False:
            withdrawn.update(_retention_identity({"headline":row.get("headline"),"link":row.get("source_url"),
                "story_id":row.get("story_id"),"event_key":row.get("event_key"),"_archived_slug":row.get("slug")}))
    report=[]
    for category in categories:
        key=category["category_key"];hero=category.get("hero") or {}
        current=list(category.get("cards") or [])
        past=prior.get(key) or {}
        candidates=[];seen=_retention_identity(hero)
        hero_age=age(hero)
        if hero_age is not None:
            hero["_rolling_earlier"]=hero_age>48
            hero["published"]=format_date(hero.get("source_published_raw") or hero.get("first_published") or hero.get("date") or "")
        # Old copy must not repeat a protected material-update transaction.
        # After commit, its canonical can enter through the archive as usual.
        for origin,items in (("current",current),("previous",[past.get("hero"),*list(past.get("cards") or [])]),("archive",archive_items(category))):
            for item in items:
                if not isinstance(item,dict) or not item.get("headline") or not item.get("link"):continue
                if item.get("editorial_eligible") is False or item.get("ranking_eligible") is False or item.get("withdrawn"):continue
                if origin!="current" and item.get("pre_generation_material_update"):continue
                original_age=age(item)
                if original_age is None or original_age < -1:continue
                # A newly generated stale source is not allowed to bootstrap a
                # historical story. Previously published inventory may remain.
                if origin=="current" and original_age>48 and not (item.get("_rolling_retained") or item.get("_archive_recovery") or item.get("_rolling_earlier")):
                    continue
                identity=_retention_identity(item)
                if not identity or identity & withdrawn:continue
                clone=compact(item)
                if surface_errors(clone,key,hero=False):continue
                # The current valid version wins over earlier copies of the same event.
                if identity & seen:continue
                if any(_same_source_story(_source_from_item(clone),_source_from_item(other[2])) for other in candidates):
                    continue
                if _same_source_story(_source_from_item(clone),_source_from_item(hero)):continue
                seen.update(identity)
                clone["_rolling_retained"]=origin!="current" or bool(item.get("_rolling_retained"))
                clone["_rolling_earlier"]=original_age>48
                clone["published"]=format_date(clone.get("source_published_raw") or clone.get("first_published") or clone.get("date") or "")
                candidates.append((original_age,origin,clone))
        # Youngest reporting survives, independent of model urgency. Stable
        # ordering preserves current assignment order on equal timestamps.
        candidates.sort(key=lambda x:x[0])
        chosen=candidates[:target_cards]
        if not final:
            for entry in candidates[target_cards:]:
                if entry[2].get("pre_generation_material_update"):
                    chosen.append(entry)
        category["cards"]=[x[2] for x in chosen]
        report.append({"category":key,"total":1+len(chosen),
            "retained":sum(bool(x[2].get("_rolling_retained")) for x in chosen),
            "earlier":sum(bool(x[2].get("_rolling_earlier")) for x in chosen),
            "shortfall":max(0,target_cards-len(chosen))})
    return report
