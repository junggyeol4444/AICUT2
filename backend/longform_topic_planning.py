"""Bounded provisional topic partitioning for the long-form planner.

This stage never produces cuts or approves videos; the original planner and its
independent source review make those decisions for each provisional partition.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

try:
    from .longform_topic_hierarchy import topic_cards_from_evidence, build_topic_hierarchy, propose_cross_root_topics
    from .longform_topic_detail import combine_topic_roots, review_topic_members
except ImportError:
    from longform_topic_hierarchy import topic_cards_from_evidence, build_topic_hierarchy, propose_cross_root_topics
    from longform_topic_detail import combine_topic_roots, review_topic_members


def build_large_topic_partitions(proposals, extracted, request, *, max_characters=24000,
                                 checkpoint=None, cache_identity=None, progress=None):
    """Return bounded source-event partitions and retain unassigned evidence.

    ``EXCLUDE`` applies only to one source card in one provisional topic. It
    remains a hypothesis even if all of an event's cards were marked EXCLUDE:
    the final planner can still reconsider the original event. Unquoted cards
    and fragments outside this topic always make that preliminary decision
    uncertain. Full event source and cuts remain outside this helper and are
    independently checked by the caller.
    """
    if type(max_characters) is not int or max_characters<512:
        raise ValueError('주제 선정 전달 한도가 올바르지 않습니다.')
    originals={p['evidence_id']:p for p in proposals}
    if len(originals)!=len(proposals):raise ValueError('사건 식별자가 중복됐습니다.')
    cards=topic_cards_from_evidence(extracted)
    if {ref['evidence_id'] for card in cards for ref in card['source_refs']}!=set(originals):
        raise ValueError('주제 후보와 원본 사건의 범위가 다릅니다.')
    path=Path(checkpoint) if checkpoint and cache_identity else None
    def read_cache(suffix):
        candidate=Path(str(path)+suffix) if path else None
        if candidate and candidate.is_file():
            try:return json.loads(candidate.read_text(encoding='utf-8'))
            except (ValueError,OSError):pass
        return None
    def saver(suffix):
        if not path:return None
        candidate=Path(str(path)+suffix)
        def save(value):
            candidate.parent.mkdir(parents=True,exist_ok=True)
            temp=Path(str(candidate)+'.tmp')
            temp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False),encoding='utf-8')
            os.replace(temp,candidate)
        return save
    hierarchy=build_topic_hierarchy(cards,request,max_characters=max_characters//2,
        checkpoint=read_cache('.hierarchy.json'),save_checkpoint=saver('.hierarchy.json'),
        cache_identity=cache_identity,progress=(lambda *_:progress()) if progress else None)
    chosen=propose_cross_root_topics(hierarchy,request,max_characters=max_characters//2,
        checkpoint=read_cache('.cross-root.json'),save_checkpoint=saver('.cross-root.json'),
        cache_identity=cache_identity,progress=(lambda *_:progress()) if progress else None)
    by_id={card['id']:card for card in cards}
    event_card_ids={}
    for card in cards:
        for ref in card['source_refs']:
            event_card_ids.setdefault(ref['evidence_id'],set()).add(card['id'])
    partitions=[]; assessed=set()
    def make_partition(label, card_ids, decisions=None):
        event_cards={}
        for card_id in card_ids:
            card=by_id[card_id]
            for ref in card['source_refs']:
                event_cards.setdefault(ref['evidence_id'],[]).append((card,ref))
        selected=[]; excluded=[]
        for identity,items in event_cards.items():
            states=[decisions.get(card['id'],'UNCERTAIN') if decisions else 'UNCERTAIN' for card,_ in items]
            # A different fragment of the same event may be under another root.
            # Its absence here is not evidence that the event is unrelated.
            uncertain=(any(ref['quote_status']=='not_identified' for _,ref in items)
                       or {card['id'] for card,_ in items} != event_card_ids[identity])
            if uncertain:
                preliminary='UNCERTAIN'
            elif decisions and all(state=='EXCLUDE' for state in states):
                preliminary='EXCLUDE';excluded.append(identity)
            elif decisions and any(state=='INCLUDE' for state in states):
                preliminary='INCLUDE'
            else:
                preliminary='UNCERTAIN'
            selected.append({'evidence_id':identity,'source_envelope':originals[identity].get('source_envelope'),
                'independence_score':originals[identity].get('independence_score'),
                'preliminary_decision':preliminary,
                'prior_context_hypotheses':originals[identity].get('prior_context_hypotheses',[]),
                'source_hypotheses':[{'summary':card['summary'],'summary_is_hypothesis':True,'uncertainty':card['uncertainty'],
                                      'source_ref':ref} for card,ref in items]})
        return {'topic':label,'proposals':selected,'excluded_ids':excluded},set(event_cards)
    def add_partition(label,card_ids,decisions=None):
        partition,events=make_partition(label,card_ids,decisions)
        if partition['proposals']:partitions.append(partition)
        assessed.update(events)
    for index,topic in enumerate(chosen['topics']):
        combined=combine_topic_roots(hierarchy,topic['root_ids'],topic['summary'],topic['uncertainty'])
        detail=review_topic_members(combined,request,max_characters=max_characters//2,
            checkpoint=read_cache(f'.detail-{index}.json'),save_checkpoint=saver(f'.detail-{index}.json'),
            cache_identity=cache_identity,progress=(lambda *_:progress()) if progress else None)
        root=combined['root_ids'][0]
        results=detail['topics'][root]
        add_partition(topic,[item['card_id'] for item in results],
                      {item['card_id']:item['decision'] for item in results})
    unassigned={item['root_id'] for item in chosen['unassigned']}
    unassigned_partition_start=len(partitions)
    if unassigned:
        def leaves(identity):
            node=hierarchy['nodes'][identity]
            return [identity] if not node['children'] else [leaf for child in node['children'] for leaf in leaves(child)]
        label={'summary':'미배정 사건의 주제 관계 재검토',
               'uncertainty':'다른 운반 묶음의 사건과 연결 여부는 확인되지 않음',
               'reason':'미배정 사건을 별도로 검토'}
        pending=[]
        for root in hierarchy['root_ids']:
            if root not in unassigned:continue
            members=leaves(root)
            single,_=make_partition(label,members)
            # A provisional root can contain many distinct source cards. If it
            # will not fit, split the transport group, not the footage or video.
            units=([members] if len(json.dumps(single,ensure_ascii=False))<=max_characters
                   else [[member] for member in members])
            for unit in units:
                candidate,_=make_partition(label,pending+unit)
                if pending and len(json.dumps(candidate,ensure_ascii=False))>max_characters:
                    add_partition(label,pending);pending=[]
                piece,_=make_partition(label,unit)
                if len(json.dumps(piece,ensure_ascii=False))>max_characters:
                    raise ValueError('미배정 원본 근거 하나가 전달 한도를 넘었습니다. 분석 자료는 보존됩니다.')
                pending.extend(unit)
        if pending:add_partition(label,pending)
    if assessed!=set(originals):raise ValueError('주제별 검토에서 원본 사건이 누락됐습니다.')
    if not partitions and originals:
        raise ValueError('원본 사건의 주제별 관련성을 확정하지 못했습니다. 분석 자료는 보존됩니다.')
    for partition in partitions:
        if len(json.dumps(partition,ensure_ascii=False))>max_characters:
            raise ValueError('한 주제의 사건 근거가 모델 전달 한도를 넘었습니다. 분석 자료는 보존됩니다.')
    # Even if all root summaries were compared together, splitting an unassigned
    # root into multiple final planning requests leaves the source cards in those
    # requests unexamined against one another. Preserve that limitation so the
    # final independent review checks potential duplicate videos and the user is
    # told that some distant relationships may have been missed.
    scope=('partial' if len(partitions)-unassigned_partition_start>1
           else chosen.get('comparison_scope','complete'))
    return {'partitions':partitions,'unassigned':chosen['unassigned'],'source_cards':cards,
            'comparison_scope':scope}
