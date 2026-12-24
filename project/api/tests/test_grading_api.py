"""Current task-checking HTTP contract, input boundaries and exact results."""
import json
from uuid import uuid4
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from api.application import create_app
from api.tests.support import photo,payload,TOKEN,headers

PATH='/internal/v3/grading'

@pytest.mark.parametrize('metadata',['broken','[]','{"contract_version":"photo-grade.v3","task_number":NaN}'])
def test_manual_bad_metadata_fails_before_any_preparation(client,metadata,monkeypatch):
    async def forbidden(*args,**kwargs):raise AssertionError('No model call for malformed input')
    monkeypatch.setattr('pipeline.runner.prepare_task',forbidden)
    response=client.post(PATH+'/from-images',headers=headers(),files=[
        ('metadata',(None,metadata,'application/json')),
        ('task_image',('task.png',photo(),'image/png')),
        ('solution_images',('student.png',photo(),'image/png'))])
    assert response.status_code==422
    assert response.json()['error']['code']=='invalid_task_snapshot'

@pytest.fixture
def client(settings,monkeypatch):
    settings.internal_grading.token=SecretStr(TOKEN)
    settings.internal_grading.enabled=False
    settings.local_demo_ai.enabled=True
    settings.local_demo_ai.allow_live=False
    def forbidden(*a,**k):raise AssertionError('Real model calls forbidden')
    monkeypatch.setattr('pipeline.common.helpers.system.provider.Provider',forbidden)
    with TestClient(create_app(settings)) as c:yield c


def post(client,data=None,auth=None):
    data=payload(14) if data is None else data
    data['contract_version']='photo-grade.v3'
    return client.post(PATH,headers=headers() if auth is None else auth,
       files=[('metadata',(None,json.dumps(data),'application/json')),
              ('solution_images',('student.png',photo(),'image/png'))])


@pytest.mark.parametrize('number', [14, 15, 18])
def test_v3_mock_end_to_end_and_request_headers(client,number):
    result=post(client,payload(number))
    assert result.status_code==200,result.text
    body=result.json()
    assert body['is_graded'] is True and 'solution' in body
    assert 'ocr' not in body and 'analysis' not in body
    assert body['solution']['steps'][0]['analysis']['status']=='ok'
    assert body['task']['task_number']==number
    assert result.headers['x-grading-contract-version']=='photo-grade.v3'
    assert result.headers['x-request-id']
    assert result.headers['cache-control']=='no-store'


def test_unauthorized_body_never_reaches_runner(client):
    response=post(client,auth={})
    assert response.status_code==401


def test_v3_capabilities_and_retired_v2_is_absent(client):
    assert client.get(PATH+'/capabilities',headers=headers()).json()['contract_version']=='photo-grade.v3'
    assert client.get('/internal/v2/grading/capabilities',headers=headers()).status_code == 404


def test_task_score_cannot_be_selected_by_caller(client):
    data=payload(14);data['task']['max_score']=4
    assert post(client,data).status_code==422


def test_v3_is_not_exposed_when_local_api_disabled(settings):
    settings.local_demo_ai.enabled=False
    with TestClient(create_app(settings)) as c:assert c.get(PATH+'/capabilities').status_code==404


def test_unvalidated_service_result_cannot_be_returned(client,monkeypatch):
    async def fabricated(*args):return '{"score":2}'
    monkeypatch.setattr('pipeline.runner.run_prepared',fabricated)
    response=post(client)
    assert response.status_code==502 and 'solution' not in response.json()


def test_run_artifacts_are_authenticated_and_v2_cannot_read_v3_store(client):
    h=headers();response=post(client,auth=h);assert response.status_code==200
    run=h['X-Request-ID']
    events=client.get(PATH+f'/runs/{run}/events',headers=headers())
    assert events.status_code==200
    assert client.get(PATH+f'/runs/{run}/events').status_code==401
    assert client.get(f'/internal/v2/grading/runs/{run}/events',headers=headers()).status_code==404
    assert client.delete(PATH+f'/runs/{run}',headers=headers()).status_code==204


def test_cabinet_registry_pins_actual_repository_contract(client):
    registry=client.get(PATH+'/capabilities',headers=headers()).json()
    assert registry['input_modes']==['prepared','from-images']
    assert registry['grade_analysis']['path']==PATH+'/grade-analysis'
    assert len(registry['tasks'])==7
    task=next(t for t in registry['tasks'] if t['task_number']==14)
    result=post(client)
    assert task['supported'] and task['package_available']
    assert task['response_contract']=='photo-grade.v3'
    assert result.headers['x-grading-package-id']==task['package_id']


def test_manual_preparation_enters_same_v3_pipeline(client):
    metadata={'contract_version':'photo-grade.v3','task_version_id':str(uuid4()),
              'task_id':str(uuid4()),'task_number':14,'task_image_id':str(uuid4()),
              'solution_image_ids':[str(uuid4())]}
    response=client.post(PATH+'/from-images',headers=headers(),files=[
        ('metadata',(None,json.dumps(metadata),'application/json')),
        ('task_image',('task.png',photo(),'image/png')),
        ('solution_images',('student.png',photo(),'image/png'))])
    assert response.status_code==200,response.text
    assert 'solution' in response.json() and 'ocr' not in response.json()
    assert response.json()['task']['id']==metadata['task_id']


def test_expert_regrade_retains_uncertain_and_never_calls_ocr(client,monkeypatch):
    async def forbidden(*a,**kw):raise AssertionError('OCR must not run during expert regrade')
    monkeypatch.setattr('pipeline.runner.run_prepared',forbidden)
    data={'contract_version':'expert-grading.v1','task':payload(14)['task'],'ocr_block_ids':['s1','s2'],
        'analysis':{'block_reviews':[
            {'block_id':'s1','status':'uncertain','explanation':'Не удалось прочитать','follows_from_block_ids':[]},
            {'block_id':'s2','status':'correct','explanation':'Верно','follows_from_block_ids':[]}],
            'summary':None,'checks':None,'student_answer':None,'strengths':[],'findings':[]}}
    response=client.post(PATH+'/grade-analysis',headers=headers(),json=data)
    assert response.status_code==200,response.text
    assert response.headers['x-grading-contract-version']=='expert-grading.v1'
    assert response.json()['grading']['score']==2
    assert set(response.json())=={'grading'}


def test_api_returns_exact_validated_server_assembly_for_plain_json_responses(client,monkeypatch):
    from pipeline.runner import MockProvider
    from pipeline.state import Pipeline
    accepted=[]
    original=Pipeline.finalize
    def finalize(pipeline):
        raw=original(pipeline);accepted.append(raw);return raw
    class Whitespace(MockProvider):
        async def chat(self,*args,**kwargs):
            message=await super().chat(*args,**kwargs)
            message['content']=' \t\r\n'+message['content']+'\n '
            assert not message.get('tool_calls')
            return message
    monkeypatch.setattr('pipeline.runner.MockProvider',Whitespace)
    monkeypatch.setattr(Pipeline,'finalize',finalize)
    response=post(client)
    assert response.status_code==200,response.text
    assert accepted and response.text==accepted[-1]
    assert response.json()['is_graded'] is True
    assert response.json()['grading']['score']==0


@pytest.mark.parametrize('reply', ['valid', 'invalid', 'timeout', 'hang', 'internal'])
def test_optional_photo_navigation(settings, monkeypatch, reply):
    import asyncio
    from pipeline.common.helpers.system.mock_provider import MockProvider
    calls = []

    class Provider(MockProvider):
        supports_json_schema = True

        async def chat(self, messages, tools=None, **options):
            if 'response_schema' in options:
                calls.append('navigation')
                assert not options['think'] and len(messages) == 2
                if reply == 'internal':
                    raise RuntimeError('unavailable')
                if reply == 'hang':
                    await asyncio.sleep(10)
                if reply == 'timeout':
                    raise TimeoutError
                return {'content': '{"1":[[1,10,20,500,130]]}' if reply == 'valid' else '{"1":[]}'}
            content = messages[1]['content']
            value = json.loads(content[0]['text'] if isinstance(content, list) else content)
            phase = value.get('mode',value.get('stage'))
            calls.append(phase)
            assert options['think'] is (phase in ('join_reading','analysis','grading'))
            return await super().chat(messages, tools, **options)

    settings.internal_grading.token = SecretStr(TOKEN)
    settings.local_demo_ai.enabled = settings.local_demo_ai.allow_live = True
    settings.llm.provider = 'openai'
    if reply == 'hang':
        settings.photo.deadline_seconds = 3
    monkeypatch.setattr('pipeline.common.helpers.system.provider.Provider', lambda _: Provider())
    data, h = payload(15), headers()
    with TestClient(create_app(settings)) as client:
        response = post(client, data, h)
        assert response.status_code == 200, response.text
        assert response.json()['is_graded'] and 'navigation' not in response.json()
        assert calls[-3:] == ['analysis', 'grading', 'navigation'] and calls.count('navigation') == 1
        key = response.headers.get('x-navigation-artifact-id')
        if reply != 'valid':
            assert not key
            return
        assert key
        path = PATH + f"/runs/{h['X-Request-ID']}/artifacts/{key}"
        assert client.get(path).status_code == 401
        result = client.get(path, headers=headers()).json()
        assert result == {'solution_image_ids':data['solution_image_ids'],
                          'navigation':[[{'page':1,'bbox':[10,20,500,130],'kind':'text'}]]}
