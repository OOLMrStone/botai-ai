"""Frozen source identity, atomic votes and validation race protection."""
import asyncio
import json
import pytest
from pipeline.state import Pipeline, AccessDenied
from pipeline.files import READ_ORDER
from pipeline.retries import invalid_response
from pipeline import runner as v3_service
from pipeline.tests.test_contract_pipeline import task, ocr, read_to, write, analysis, final
from pipeline.tests.fixtures import layout_for, run_frozen_pipeline


async def ready():
    p=Pipeline(task(),['image-1']);p.prepare_stage();return p


@pytest.mark.parametrize('text',['$x=8$','$$x = 7$$',r'$x={7}$'])
async def test_even_equivalent_tex_cannot_replace_accepted_source(text):
    p=await ready()
    assert (await p.accept_reading({'lines':['$x=[неразборчиво]$']},{(0,0):['7','7',None]}))['accepted']
    result=await write(p,'ocr_result.json',ocr([text]))
    assert not result['accepted']
    assert p.reading_lines==[{'id':'l1','text':'$x=7$'}]
    assert (await p.accept_response(json.dumps(layout_for(ocr(['$x=7$'])))))['accepted']


async def test_each_fragment_uses_its_own_majority_without_changing_other_text():
    p=await ready()
    source={'lines':['$[неразборчиво]+[неразборчиво]$','повтор','повтор']}
    result=await p.accept_reading(source,{(0,0):['1','1',None],(0,1):[None,None,'2']})
    assert result['accepted']
    assert [line['text'] for line in p.reading_lines]==['$1+[неразборчиво]$','повтор','повтор']


@pytest.mark.parametrize('glyphs', [('⎡', '⎢', '⎣'), ('⎧', '⎨', '⎩'), ('┌', '│', '└')])
async def test_bracket_pieces_cannot_be_frozen_as_separate_lines(glyphs):
    p = await ready()
    lines = [f'{glyph} $x={index}$' for index, glyph in enumerate(glyphs, 1)]
    result = await p.accept_reading({'lines': lines}, {})
    assert not result['accepted'] and p.reading_lines is None
    assert invalid_response('Invalid reading', result['errors']).details['reason_code'] == 'split_group_bracket'


def test_cropped_strip_and_other_tasks_can_keep_partial_group_format():
    source = {'lines': ['[', '$x=1$']}
    number14 = Pipeline(task(), ['image-1'])
    number15 = Pipeline(task(15), ['image-1'])
    assert not number14.reading_errors(source, allow_empty=True)
    assert not number15.reading_errors(source)


async def test_reading_retries_disconnected_bracket_only_on_join():
    p = await ready()
    partial = {'lines': ['[', '$x=1$']}
    complete = {'lines': [r'$\left[\begin{array}{l}x=1\\x=2\end{array}\right.$']}
    outputs = iter([partial, partial, complete])
    messages_seen = []

    class Reader:
        async def chat(self, messages, **kwargs):
            messages_seen.append(messages[-1]['content'])
            return {'content': json.dumps(next(outputs))}

    reader = Reader()
    budget = v3_service.ModelTurnBudget(3)
    strip = await v3_service.reading_step(
        reader, p, '', {'mode': 'strip_reading'}, [], step='ocr.photo.1.strip.1', budget=budget, trace=None,
    )
    assert strip == partial
    final = await v3_service.reading_step(
        reader, p, '', {'mode': 'join_reading', 'strips': [strip]}, [],
        step='ocr.join', budget=budget, trace=None, accept=lambda result: p.accept_reading(result, {}),
    )
    assert final == complete and p.reading_lines == [{'id': 'l1', 'text': complete['lines'][0]}]
    assert 'split_group_bracket' in messages_seen[-1]


@pytest.mark.parametrize('bracket', [
    '[', '$[$', r'$\{$', r'$\lbrack$', r'$\lbrace$', r'\([\)', r'\[\{\]', r'$\bigl[$',
    r'$$\Bigl\lbrace$$', r'┌ \(x=1\)', r'└ \[x=2\]',
])
async def test_standalone_bracket_cannot_be_frozen_as_a_group(bracket):
    p = await ready()
    result = await p.accept_reading({'lines': [bracket, '$x=1$', '$x=2$']}, {})
    assert not result['accepted'] and p.reading_lines is None
    assert invalid_response('Invalid reading', result['errors']).details['reason_code'] == 'split_group_bracket'


def test_bracket_format_check_ignores_ordinary_long_or_ambiguous_reading():
    p = Pipeline(task(), ['image-1'])
    assert not p.reading_errors({'lines': ['[' + ' ' * 15_000 + '$x=1$']})
    assert not p.reading_errors({'lines': [r'$\lbrack0;1\rbrack$', r'$\lbrace1,2\rbrace$']})
    assert 'split_group_bracket' in p.reading_errors({'lines': [' ' * 15_000 + r'\(\lbrace\)']})[0]


async def test_complete_groups_preserve_distinct_brackets_and_nested_scope():
    p = await ready()
    lines = [
        r'$x\in[-2;3]$',
        r'$\left[\begin{array}{l}x=1\\\left\{\begin{array}{l}x=2\\y=3\end{array}\right.\quad k\in\mathbb{Z}\end{array}\right.$',
    ]
    assert (await p.accept_reading({'lines': lines}, {}))['accepted']
    assert [line['text'] for line in p.reading_lines] == lines


async def test_unknown_evidence_address_cannot_replace_a_real_fragment():
    p=await ready()
    for votes in ({(1,0):['7']*3},{(0,1):['7']*3},{(0,0):['7']*3,(1,0):['8']*3}):
        result=await p.accept_reading({'lines':['[неразборчиво]']},votes)
        assert not result['accepted'] and p.reading_lines is None
        assert invalid_response('bad',result['errors']).details['reason_code']=='reading_evidence_missing'


@pytest.mark.parametrize('answer',[['l2','l1'],['l1','l1'],['missing'],['l1','missing']])
async def test_answer_only_selects_existing_lines_once_in_order(answer):
    p=await ready();await p.accept_reading({'lines':['$x=7$','$y=8$']},{})
    layout=layout_for(ocr(['$x=7$','$y=8$']));layout['answer_line_ids']=answer
    assert not (await p.accept_response(json.dumps(layout)))['accepted']
    assert not p.accepted_results


@pytest.mark.parametrize('source',[{}, {'lines':[]},{'lines':['a\nb']},{'lines':['[неразборчиво?]']}])
async def test_invalid_merge_is_rejected_before_readers(source,monkeypatch):
    async def forbidden(*args,**kwargs):raise AssertionError('Readers must not be called')
    monkeypatch.setattr(v3_service,'independent_reading',forbidden)
    p=await ready()
    with pytest.raises(AccessDenied):await v3_service.resolve_reading(None,p,[],source)


@pytest.mark.parametrize('operation',['reading','layout','analysis','grading'])
async def test_rejection_during_tex_validation_cannot_be_overwritten(operation,monkeypatch):
    p=await ready();source={'lines':['$x=7$']};layout=layout_for(ocr(source['lines']))
    if operation!='reading':await p.accept_reading(source,{})
    if operation in ('analysis','grading'):
        await p.accept_response(json.dumps(layout));p.prepare_stage()
    if operation=='grading':
        await p.accept_response(json.dumps({'statuses':[{'id':'s1','status':'ok','explanation':'Верно','caused_by':[]}]}));p.prepare_stage()
    entered=asyncio.Event();release=asyncio.Event()
    async def pending(value,*args):entered.set();await release.wait();return []
    monkeypatch.setattr('pipeline.state.tex_errors',pending)
    if operation=='reading':awaitable=p.accept_reading(source,{})
    else:
        candidate=layout if operation=='layout' else ({'statuses':[{'id':'s1','status':'ok','explanation':'Верно','caused_by':[]}]} if operation=='analysis' else {'grading':{'score':1,'criterion':'Критерий','explanation':'Верно'}})
        awaitable=p.accept_response(json.dumps(candidate))
    pending_task=asyncio.create_task(awaitable);await asyncio.wait_for(entered.wait(),2)
    p._reject('attack');rejected=p.finalize();release.set()
    with pytest.raises(AccessDenied,match='State changed'):await pending_task
    assert p.finalize()==rejected and json.loads(rejected)['is_graded'] is False


async def test_concurrent_reading_acceptance_commits_exactly_one_snapshot(monkeypatch):
    p=await ready();entered=asyncio.Event();release=asyncio.Event();calls=0
    async def pending(value,*args):
        nonlocal calls
        calls+=1
        if calls==2:entered.set()
        await release.wait();return []
    monkeypatch.setattr('pipeline.state.tex_errors',pending)
    pending_tasks=[asyncio.create_task(p.accept_reading({'lines':[f'$x={n}$']},{})) for n in (7,8)]
    await asyncio.wait_for(entered.wait(),2);release.set()
    outcomes=await asyncio.gather(*pending_tasks,return_exceptions=True)
    assert sum(type(x) is dict and x.get('accepted') for x in outcomes)==1
    assert sum(isinstance(x,AccessDenied) for x in outcomes)==1
    assert p.reading_lines in ([{'id':'l1','text':'$x=7$'}],[{'id':'l1','text':'$x=8$'}])


async def test_independent_reader_gets_tex_rules_but_no_ocr_contract_or_reference():
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            text=json.dumps(messages,ensure_ascii=False)
            assert 'SECRET ANSWER' not in text and 'SECRET STATEMENT' not in text
            assert 'ocr_contract.py' not in text and 'Formula strings use TeX' not in text
            assert 'TeX' in text and 'ocr_specialties.md' in text
            assert tools is None
            assert messages[0]['role']=='system'
            assert v3_service.READER_PATH in messages[0]['content']
            assert kwargs['think'] is False
            return {'role':'assistant','content':'{"reading":"7"}'}
    p=await ready();provider=Reader()
    assert await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')=='7'
    assert provider.calls==1
    assert 'pipeline/common/prompts/reading.md' not in p.allowed_read_paths


async def test_file_write_tool_cannot_bypass_analysis_response_validation():
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    class Premature(v3_service.MockProvider):
        attempted=0
        async def chat(self,messages,tools=None,**kwargs):
            if self.calls==1:
                self.attempted+=1
                assert all(t['function']['name']=='reject_submission' for t in tools)
                return v3_service.tool_call('write_file',{'path':'analysis_result.json','content':'{}'},999)
            return await super().chat(messages,tools,**kwargs)
    p=Pipeline(task(),['image-1']);provider=Premature()
    with pytest.raises(LLMResponseFormatError):await run_frozen_pipeline(p,provider)
    assert provider.attempted==1
    assert p.stage==1 and set(p.accepted_results)=={'ocr_result.json'}


async def test_reader_truncation_gets_one_bounded_retry_without_reasoning():
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            assert tools is None and kwargs['max_output_tokens']==4096
            if self.calls==1:
                assert kwargs['think'] is False
                raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
            assert kwargs['think'] is False and 'tool_choice' not in kwargs
            return {'role':'assistant','content':'{"reading":"7"}'}
    p=await ready();provider=Reader()
    assert await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')=='7'
    assert provider.calls==2


async def test_repeated_reader_truncation_never_becomes_a_vote():
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,messages,tools=None,**kwargs):
            self.calls+=1
            raise LLMResponseFormatError('truncated',details={'provider_failure':'provider_output_truncated'})
    p=await ready();provider=Reader()
    with pytest.raises(LLMResponseFormatError):
        await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')
    assert provider.calls==2 and p.reading_lines is None


async def test_repeated_reader_format_failure_is_bounded_and_never_becomes_a_vote():
    from pipeline.common.helpers.system.errors import LLMResponseFormatError
    class Reader:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return {'role':'assistant','content':'{"reading":false}'}
    p=await ready();provider=Reader()
    with pytest.raises(LLMResponseFormatError):
        await v3_service.independent_reading(provider,p,[],'x=⟪ФРАГМЕНТ⟫')
    assert provider.calls==4 and p.reading_lines is None


def test_nested_proof_rules_belong_to_geometry_specialties_only():
    from pipeline.files import RepositoryFiles
    from pipeline.runner import reader_instructions

    heading = '#### Правые фигурные скобки в доказательстве'
    rules = []
    for number in range(14, 21):
        files = RepositoryFiles(number)
        specialties = files.read('pipeline/{task_number}/prompts/ocr_specialties.md')
        reading = files.read('pipeline/common/prompts/reading.md')
        assert 'внешнего массива' not in reading
        prompt = reader_instructions(Pipeline(task(number), ['page']))
        assert prompt.count(heading) == int(number in (15, 18))
        if number in (15, 18):
            rules.append(specialties.split(heading)[1].split('### Вычисление')[0].strip())
        else:
            assert 'внешнего массива' not in prompt
    assert rules[0] == rules[1] and 'внешнего массива' in rules[0]


async def test_geometry_inference_groups_premises_before_the_conclusion():
    inference = r'$\left.\begin{array}{l}SO\perp(ABC)\ \text{(дано)}\\AB\subset(ABC)\end{array}\right\}\Rightarrow SO\perp AB$'
    no_arrow = r'$\left.\begin{array}{l}x>0\\y<1\end{array}\right\}$'
    pipeline = Pipeline(task(15), ['page'])
    pipeline.prepare_stage()
    assert (await pipeline.accept_reading({'lines': [inference, no_arrow]}, {}))['accepted']
    assert (await pipeline.accept_response(json.dumps(layout_for(ocr([inference, no_arrow])))))['accepted']
    assert [step['lines'] for step in pipeline.accepted_results['ocr_result.json']['steps']] == [[inference], [no_arrow]]


async def test_nested_geometry_inference_survives_grouping_as_one_source_line():
    for number in (15, 18):
        pipeline = Pipeline(task(number), ['page'])
        pipeline.prepare_stage()
        nested = (r'$\left.\begin{array}{l}\left.\begin{array}{l}a\perp b\\c\perp b'
                  r'\end{array}\right\}\Rightarrow a\parallel c\\c\perp d'
                  r'\end{array}\right\}\Rightarrow a\perp d$')
        source = {'lines': [nested], 'regions': [[1, 10, 20, 980, 450]]}
        assert (await pipeline.accept_reading(source, {}))['accepted']
        assert (await pipeline.accept_response(json.dumps(layout_for(ocr([nested])))))['accepted']
        assert pipeline.accepted_results['ocr_result.json']['steps'][0]['lines'] == [nested]


@pytest.mark.parametrize('number', [15, 18])
async def test_geometry_joins_require_one_group_even_when_the_strip_stops_at_the_brace(number):
    p = Pipeline(task(number), ['page'])
    p.prepare_stage()
    partial = [r'$OH \subset (BHD),\quad SC \perp OH$ (по постр)',
               r'$BD \subset (BHD),\quad SC \perp BD$ (по док) $\} \Rightarrow SC \perp (BHD)$ (по приз)']
    assert not p.reading_errors({'lines': partial}, allow_empty=True)
    broken = {'lines': partial, 'regions': [[1, 0, 100, 550, 170], [1, 0, 180, 900, 250]]}
    response = await p.accept_reading(broken, {})
    assert not response['accepted'] and p.reading_lines is None
    assert 'split_group_bracket' in response['errors'][0]
    group = (r'$\left.\begin{array}{l}OH \subset (BHD),\quad SC \perp OH\text{ (по постр)}\\'
             r'BD \subset (BHD),\quad SC \perp BD\text{ (по док)}\end{array}\right\}'
             r'\Rightarrow SC \perp (BHD)$ (по приз)')
    # A student may actually write a premise twice, at different positions.
    complete = {'lines': [partial[0], group, partial[0], r'$k\in\{1;3\}\Rightarrow k>0$'],
                'regions': [[1, 0, 10, 450, 90], [1, 0, 100, 900, 250],
                            [1, 0, 260, 450, 350], [1, 0, 360, 500, 460]]}
    assert (await p.accept_reading(complete, {}))['accepted']
    assert [row['text'] for row in p.reading_lines] == complete['lines']


@pytest.mark.parametrize('line', [
    r'$\}\Rightarrow2x=0$', r'$\}\;\Rightarrow x$', r'$\} \Longrightarrow x$',
    r'\(\rbrace \quad \implies x\)', r'\[\}\,\Rightarrow a=b\]',
])
def test_geometry_implication_recognizes_tex_spacing_and_numeric_conclusions(line):
    flow = Pipeline(task(15), ['page'])
    assert 'split_group_bracket' in flow.reading_errors({'lines': [line]})[0]
    assert not flow.reading_errors({'lines': [r'$\}\Rightarrowfoo$']})
