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


def select_incremental_sources(client,cache,key,label,rows):
    if not rows:return []
    unique=[];seen=set()
    for row in rows:
        url=normalize_cache_url(row.get("link"))
        title=" ".join(str(row.get("title") or "").casefold().split())
        if not url or ("url",url) in seen or ("title",title) in seen:continue
        seen.update({("url",url),("title",title)})
        unique.append(row)
        if len(unique)>=12:break
    if not unique:return []
    fingerprint=cache_hash({"v":"incremental-plan-v1","category":key,
        "sources":[_copy_key(key,s,False) for s in unique]})
    plan=cache.get("assignment_plans",fingerprint)
    if plan is CACHE_MISS:
        plan=run_assignment_editor(client,key,label,unique,card_count=5)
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
        if len(selected)>=6:break
    return selected


def plan_for_selected_sources(sources):
    choices=[]
    for index,source in enumerate(sources,1):
        choice=dict(source.get("_plain_assignment") or {})
        choice["source_index"]=index
        choice.setdefault("angle",source.get("title",""));choice.setdefault("urgency_score",5)
        choices.append(choice)
    return {"hero":choices[0],"cards":choices[1:],"rejected":[]} if choices else None


def fill_incremental_cards(client,copy_cache,category,sources,*,phase,tracker,reserve,target):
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
    pending=pending[:max(0,min(2,8-len(cards)))]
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
