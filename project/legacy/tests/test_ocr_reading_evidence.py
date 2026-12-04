"""Reading evidence binds locations, not the spelling of mathematical markup."""
import json
import pytest
from app.grading.pipeline import Pipeline, AccessDenied
from app.grading.file_access import READ_ORDER
from app.grading.retry import invalid_response
from app.grading import v3_service
from tests.test_contract_pipeline import task, ocr, read_to, write, analysis, final


async def ready():
    p=Pipeline(task(),['image-1']);await read_to(p,0,4);return p


def record(p,source,resolved,groups,step_id='s1',line_index=0):
    p.record_resolved_line(source,resolved,groups,step_id=step_id,line_index=line_index)


@pytest.mark.parametrize('text', ['$x=7$', '$$x = 7$$', r'$x={7}$'])
async def test_reading_does_not_compare_plain_text_with_math_markup(text):
    p=await ready();record(p,'x=[неразборчиво]','x=7',[['7','7',None]])
    # The semantic transcription remains the main OCR's responsibility.
    result=await write(p,'ocr_result.json',ocr([text]))
    assert result['accepted'] is True
    assert p.accepted_results['ocr_result.json']['steps'][0]['lines']==[text]


async def test_partial_rereading_replaces_obsolete_line_evidence():
    p=await ready()
    record(p,'[неразборчиво]+[неразборчиво]','1+[неразборчиво]',[['1','1',None],[None,None,None]])
    record(p,'1+[неразборчиво]','1+2',[['2','2',None]])
    assert (await write(p,'ocr_result.json',ocr(['$1+2$'])))['accepted']


async def test_evidence_cannot_be_moved_to_another_step_or_line():
    p=await ready();record(p,'[неразборчиво]','[неразборчиво]',[[None,None,None]])
    for value in (ocr(['7','[неразборчиво]']), {'steps':[dict(id='s1',type='other',title='Запись',lines=['7','[неразборчиво]'],figure=None)],'answer':None}):
        result=await write(p,'ocr_result.json',value)
        assert not result['accepted']
        assert 'reading_marker_count' in ' '.join(result['errors'])
    result=await write(p,'ocr_result.json',ocr(['$[неразборчиво]$']))
    assert result['accepted']


@pytest.mark.parametrize('vote,lines', [('7',['[неразборчиво]']),(None,['7']),(None,['[неразборчиво]+[неразборчиво]'])])
async def test_markers_exactly_match_unresolved_votes(vote,lines):
    p=await ready();record(p,'[неразборчиво]',vote or '[неразборчиво]',[[vote,vote,vote]])
    result=await write(p,'ocr_result.json',ocr(lines))
    assert not result['accepted']
    assert invalid_response('bad',result['errors']).details['reason_code']=='reading_marker_count'


async def test_resolved_address_must_still_exist():
    p=await ready();record(p,'[неразборчиво]','7',[['7','7',None]],'s2')
    result=await write(p,'ocr_result.json',ocr(['$x=7$']))
    assert not result['accepted']
    assert invalid_response('bad',result['errors']).details['reason_code']=='reading_line_missing'


async def test_marker_without_evidence_has_specific_diagnostic():
    p=await ready();result=await write(p,'ocr_result.json',ocr(['[неразборчиво]']))
    assert invalid_response('bad',result['errors']).details['reason_code']=='reading_evidence_missing'


async def test_json_whitespace_does_not_rewrite_accepted_bytes():
    p=await ready()
    raw=' \t\r\n'+json.dumps(ocr())+'\n '
    assert (await p.execute('write_file',{'path':'ocr_result.json','content':raw}))['accepted']
    await read_to(p,4,10)
    assert (await p.execute('read_file',{'path':'ocr_result.json'}))['content']==raw
    await write(p,'analysis_result.json',analysis(ocr()));await read_to(p,10,14)
    raw='\n'+json.dumps(final(p,analysis(ocr())))+'\n'
    assert (await p.execute('write_file',{'path':'result.json','content':raw}))['accepted']
    assert p.finalize()==raw


@pytest.mark.parametrize('step,index',[('x1',0),('s0',0),('s1000',0),('s1',True),('s1',-1),('s1',64)])
async def test_invalid_address_is_rejected_before_paid_readers(step,index,monkeypatch):
    async def forbidden(*args):raise AssertionError('Provider must not be called')
    monkeypatch.setattr(v3_service,'independent_reading',forbidden)
    p=await ready()
    with pytest.raises(AccessDenied):
        await v3_service.resolve_ambiguity(None,p,[],'[неразборчиво]',step_id=step,line_index=index)


async def test_failed_rereading_does_not_erase_previous_evidence(monkeypatch):
    p=await ready();record(p,'[неразборчиво]','[неразборчиво]',[[None,None,None]])
    async def fail(*args):raise RuntimeError('technical failure')
    monkeypatch.setattr(v3_service,'independent_reading',fail)
    with pytest.raises(RuntimeError):
        await v3_service.resolve_ambiguity(None,p,[],'x=[неразборчиво]',step_id='s1',line_index=0)
    assert (await write(p,'ocr_result.json',ocr(['[неразборчиво]'])))['accepted']


async def test_independent_reader_never_receives_ocr_contract_or_tex_instructions():
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            text=json.dumps(messages,ensure_ascii=False)
            assert 'SECRET ANSWER' not in text and 'SECRET STATEMENT' not in text
            assert 'ocr_contract.py' not in text and 'Formula strings use TeX' not in text
            assert tools is None
            assert messages[0]['role']=='system'
            assert v3_service.READER_PATH in messages[0]['content']
            assert kwargs.get('think',True) is True
            return {'role':'assistant','content':'{"reading":"7"}'}
    p=await ready();provider=Reader()
    assert await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')=='7'
    assert provider.calls==1
    assert 'tasks/common/prompts/reading.md' not in p.allowed_read_paths


async def test_file_write_tool_cannot_bypass_analysis_response_validation():
    from app.core.errors import LLMResponseFormatError
    class Premature(v3_service.MockProvider):
        attempted=0
        async def chat(self,messages,tools=None,**kwargs):
            if self.calls==1:
                self.attempted+=1
                assert all(t['function']['name']=='reject_submission' for t in tools)
                return v3_service.tool_call('write_file',{'path':'analysis_result.json','content':'{}'},999)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1']);provider=Premature()
    with pytest.raises(LLMResponseFormatError):await v3_service.run_pipeline(p,[],provider)
    assert provider.attempted==1
    assert p.stage==1 and set(p.accepted_results)=={'ocr_result.json'}


async def test_reader_truncation_gets_one_bounded_nonreasoning_retry():
    from app.core.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            assert tools is None and kwargs['max_output_tokens']==4096
            if self.calls==1:
                assert kwargs.get('think',True)
                raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
            assert kwargs['think'] is False and 'tool_choice' not in kwargs
            return {'role':'assistant','content':'{"reading":"7"}'}
    p=await ready();provider=Reader()
    assert await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')=='7'
    assert provider.calls==2


async def test_repeated_reader_truncation_never_becomes_a_vote():
    from app.core.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
    p=await ready();provider=Reader()
    with pytest.raises(LLMResponseFormatError):
        await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')
    assert provider.calls==2 and p._readings=={}


async def test_repeated_reader_format_failure_is_bounded_and_never_becomes_a_vote():
    from app.core.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return {'role':'assistant','content':'{"reading":false}'}
    p=await ready();provider=Reader()
    with pytest.raises(LLMResponseFormatError):
        await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')
    assert provider.calls==4 and p._readings=={}
