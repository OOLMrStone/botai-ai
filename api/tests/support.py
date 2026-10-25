from io import BytesIO
from uuid import uuid4
from PIL import Image
from pipeline.task_config import MAX_SCORES

CONTRACT_VERSION = 'photo-grade.v3'
TOKEN = 'offline-api-test-token'

def photo():
    buffer = BytesIO()
    Image.new('RGB', (40, 30), 'white').save(buffer, 'PNG')
    return buffer.getvalue()

def payload(number=16, manual=False):
    common = {'contract_version': CONTRACT_VERSION, 'task_version_id': str(uuid4()),
              'solution_image_ids': [str(uuid4())]}
    if manual:
        return {**common, 'task_id': str(uuid4()), 'task_number': number, 'task_image_id': str(uuid4())}
    return {**common, 'task': {'id': str(uuid4()), 'task_number': number, 'max_score': MAX_SCORES[number],
                             'statement': 'x > 0', 'reference_answer': '(0; +∞)', 'reference_solution': None}}

def headers(run_id=None):
    return {'Authorization': 'Bearer ' + TOKEN, 'X-Request-ID': run_id or str(uuid4())}

