"""Preparation stays isolated and uses the active contract plus generic retries."""
from contextlib import nullcontext
import json
from types import SimpleNamespace as NS

import pytest

from pipeline import runner
from pipeline.common.contracts import preparation_contract
from pipeline.common.helpers.system.errors import LLMResponseFormatError, LLMTimeoutError


class Trace:
    step_context={}
    def emit(self,*args,**kwargs): pass
    def stage(self,*args): return nullcontext()


def image():
    return NS(part=lambda:{'type':'image_url','image_url':{'url':'mock-image'}})


@pytest.mark.asyncio
async def test_preparation_runs_complete_contract_after_transport_recovery(monkeypatch):
    calls=[]; validated=[];closed=[]
    value={'status':'ready','statement':'Условие','reference_answer':'7','reference_solution':None}
    async def chat(self,messages,tools=None,**kwargs):
        calls.append(messages[0]['content'])
        if len(calls)==1: raise LLMTimeoutError('temporary')
        return {'role':'assistant','content':json.dumps(value)}
    async def validate(candidate): validated.append(candidate); return []
    async def close(self): closed.append(True)
    monkeypatch.setattr(runner.MockProvider,'chat',chat)
    monkeypatch.setattr(runner.MockProvider,'close',close)
    monkeypatch.setattr(preparation_contract,'validate',validate)
    result=await runner.prepare_task(NS(llm=NS(provider='mock')),
        {'task_id':'task','task_number':14},image(),Trace())
    assert len(calls)==2 and calls[0]==calls[1]
    assert validated==[value] and closed==[True]
    assert result['max_score']==2 and result['reference_answer']=='7'


@pytest.mark.asyncio
async def test_preparation_does_not_multiply_transport_and_format_retries(monkeypatch):
    calls=0
    async def chat(self,messages,tools=None,**kwargs):
        nonlocal calls
        calls+=1
        if calls%2: raise LLMTimeoutError('temporary')
        return {'role':'assistant','content':'{"status":"ready"}'}
    monkeypatch.setattr(runner.MockProvider,'chat',chat)
    with pytest.raises(LLMResponseFormatError):
        await runner.prepare_task(NS(llm=NS(provider='mock')),
            {'task_id':'task','task_number':14},image(),Trace())
    assert calls==4
