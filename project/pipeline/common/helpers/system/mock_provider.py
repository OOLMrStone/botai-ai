"""Deterministic current-pipeline test provider; no image recognition."""
import json

class MockProvider:
    """Deterministic JSON producer for every reading and validated grading stage."""
    def __init__(self):self.calls=0
    async def close(self):pass
    async def chat(self,messages,tools=None,**kwargs):
        self.calls+=1
        content=messages[1]['content']
        if type(content) is list and content and content[0].get('type')=='image_url':
            return {'role':'assistant','content':json.dumps({
                'status':'ready','statement':'Демонстрационный пример: решите x > 0.',
                'reference_answer':'(0; +∞)','reference_solution':None},ensure_ascii=False)}
        data=json.loads(content[0]['text'] if type(content) is list else content)
        phase=data.get('stage')
        if data.get('mode') in ('strip_reading','join_reading'):
            value={'lines':['Демонстрация mock: изображения не распознавались.']}
        elif data.get('mode')=='independent_reading':
            value={'reading':None}
        elif phase=='ocr':
            value={'steps':[{'id':'s1','type':'other','title':'Запись',
                'line_ids':[line['id'] for line in data['reading_lines']]}],'answer_line_ids':[]}
        elif phase=='analysis':
            files={item['path']:item['content'] for item in data['files']}
            value={'statuses':[{'id':step['id'],'status':('uncertain' if any('[неразборчиво]' in line for line in step['lines']) else 'ok'),'explanation':'Разбор шага','caused_by':[]}
                for step in json.loads(files['ocr_result.json'])['steps']]}
        else:
            value={'grading':{'score':0,'criterion':'Демонстрация','explanation':'Это тест интерфейса, а не оценка работы.'}}
        return {'role':'assistant','content':json.dumps(value,ensure_ascii=False)}

