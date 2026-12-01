import csv
import io
import logging
import os
import re
import time
import uuid
from pathlib import Path
from threading import RLock

import pandas as pd
from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .seed import LABELS, create_seed
from .ml import Classifier
from .service import Repository, STATUSES
from .documents import KINDS, render, docx_bytes, driver_allowed
from .routing_api import router as routing_router, PlanIn, calculate as calculate_route

BASE=Path(__file__).resolve().parents[1]
DATA=Path(os.environ.get('MARSHRUT_DATA_DIR', BASE/'data')).expanduser(); DATA.mkdir(parents=True, exist_ok=True)
create_seed(DATA/'training.csv')
repo=Repository(DATA/'incidents.sqlite3')
model=Classifier(DATA/'training.csv',DATA/'classifier.joblib',DATA/'model_meta.json')
lock=RLock()
logger=logging.getLogger('marshrut_doc')
if not model.available:
    try:
        model.train()
    except Exception:
        # Liveness is preserved. Readiness and ML endpoints report a controlled 503.
        logger.exception('ML model could not be loaded or trained')

app=FastAPI(title='Маршрут.Док',version='0.1.0')
app.add_middleware(CORSMiddleware,allow_origins=['http://localhost:5173','http://127.0.0.1:5173'],allow_methods=['*'],allow_headers=['*'])
app.include_router(routing_router)

class StrictInput(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)

class IncidentIn(StrictInput):
    description: str = Field(min_length=8, max_length=5000)
    place: str = Field(default='',max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    time: str = Field(default='',max_length=64)
    routes: str = Field(default='',max_length=500)
    duration_minutes: int | None = Field(default=None,ge=1,le=10080)
    details: str = Field(default='',max_length=5000)
    safety_confirmed: bool = False
    detour_confirmed: bool = False
    stops_known: bool = False
    turnaround_confirmed: bool = False
    reserve_available: bool = False
    release_adjustment_confirmed: bool = False
    route_id: str = Field(default='',max_length=100)
    direction: str = Field(default='',max_length=100)
    affected_edge_ids: list[str] = Field(default_factory=list,max_length=1000)
    reserve_status: str = Field(default='unknown',pattern='^(unknown|available|unavailable)$')
    active_vehicles: int | None = Field(default=None,ge=0,le=1000)
    reserve_vehicles: int = Field(default=0,ge=0,le=1000)
    original_headway_minutes: float | None = Field(default=None,gt=0,le=1440)
    restrictions: str = Field(default='',max_length=2000)

    @field_validator('description')
    @classmethod
    def meaningful_description(cls,value):
        if len(re.findall(r'[а-яёa-z0-9]',value.lower())) < 3:
            raise ValueError('Описание должно содержать не менее трёх букв или цифр')
        return value

class DecisionIn(StrictInput):
    action: str = Field(max_length=100)
    route: str = Field(default='',max_length=2000)
    stops: str = Field(default='',max_length=2000)
    period: str = Field(default='',max_length=300)
    responsible: str = Field(default='',max_length=300)
    notes: str = Field(default='',max_length=5000)
    organization: str = Field(default='',max_length=500)
    organization_details: str = Field(default='',max_length=2000)
    carrier: str = Field(default='',max_length=500)
    signer_title: str = Field(default='',max_length=300)
    signer_name: str = Field(default='',max_length=300)
    document_date: str = Field(default='',max_length=32)
    document_number: str = Field(default='',max_length=100)

class StatusIn(StrictInput):
    status: str = Field(max_length=64)

class DocIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    body: str = Field(min_length=1,max_length=30000)

class RoutingSelectionIn(StrictInput):
    plan: PlanIn
    option_index: int = Field(ge=0,le=2)
    route_name: str = Field(min_length=1,max_length=200)
    graph_version: str = Field(min_length=1,max_length=100)
    acknowledged: bool

def safe(fn,*args):
    try: return fn(*args)
    except ValueError as exc: raise HTTPException(422,str(exc))

def incident(ident):
    item=repo.get(ident)
    if item is None: raise HTTPException(404,'Происшествие не найдено')
    return item

def classify(text):
    if not model.available:
        raise HTTPException(503,'Модель классификации временно недоступна. Повторите после переобучения.')
    try:
        return model.predict(text)
    except ValueError as exc:
        logger.warning('ML inference rejected without input logging: %s',type(exc).__name__)
        raise HTTPException(503,'Модель классификации временно недоступна. Повторите после переобучения.') from exc

def build_analysis(data):
    classification=classify(data['description'])
    analogs=repo.analogs(data['description'])
    ranking=repo.rank(data,analogs)
    if classification['low_confidence']:
        ranking['specialist_required']=True
        question='Уточните тип события, его влияние на движение и источник сообщения.'
        if question not in ranking['clarifying_questions']:
            ranking['clarifying_questions'].append(question)
    return {'classification':classification,'analogs':analogs,**ranking,
            'synthetic_warning':'Учебные данные и исторические случаи синтетические. Качество на реальных происшествиях не доказано.'}

@app.exception_handler(RequestValidationError)
async def validation_error(_request:Request,exc:RequestValidationError):
    errors=exc.errors()
    if any('description' in error.get('loc',()) for error in errors):
        message='Описание должно содержать от 8 до 5000 символов и не может состоять только из пробелов, emoji или спецсимволов.'
    elif any(error.get('type')=='json_invalid' for error in errors):
        message='Некорректный JSON в запросе.'
    else:
        message='Проверьте формат, типы и допустимую длину полей запроса.'
    return JSONResponse(status_code=422,content={'detail':message})

@app.exception_handler(Exception)
async def unexpected_error(request:Request,exc:Exception):
    logger.exception('Unhandled request error method=%s path=%s type=%s',request.method,request.url.path,type(exc).__name__)
    return JSONResponse(status_code=500,content={'detail':'Внутренняя ошибка обработана. Повторите запрос или обратитесь к администратору.'})

@app.middleware('http')
async def request_metadata(request:Request,call_next):
    started=time.perf_counter()
    request_id=request.headers.get('X-Request-ID') or uuid.uuid4().hex
    response=await call_next(request)
    response.headers['X-Request-ID']=request_id[:128]
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='same-origin'
    logger.info('request method=%s path=%s status=%s duration_ms=%.1f',request.method,request.url.path,response.status_code,(time.perf_counter()-started)*1000)
    return response

@app.get('/api/health')
def health(): return {'ok':model.available,'status':'ready' if model.available else 'degraded','model_version':model.meta.get('version')}

@app.get('/api/ready')
def ready():
    if not model.available: raise HTTPException(503,'Модель классификации недоступна')
    return {'ready':True,'model_version':model.meta.get('version')}

@app.get('/api/model')
def model_info():
    if not model.available: raise HTTPException(503,'Модель классификации временно недоступна')
    return model.meta

@app.post('/api/model/train')
def train():
    try:
        with lock: return model.train()
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    except Exception as exc:
        logger.exception('ML training failed without logging training contents')
        raise HTTPException(503,'Не удалось безопасно переобучить модель. Предыдущая версия не изменена.') from exc

@app.post('/api/model/examples')
async def upload_examples(file: UploadFile = File(...)):
    if not (file.filename or '').lower().endswith('.csv'): raise HTTPException(422,'Загрузите CSV')
    raw=await file.read()
    if len(raw)>2_000_000: raise HTTPException(413,'CSV слишком большой')
    try:
        incoming=pd.read_csv(io.BytesIO(raw),encoding='utf-8-sig').fillna('')
        if not {'text','label'}.issubset(incoming): raise ValueError('Нужны столбцы text и label')
        if incoming.empty or len(incoming)>1000: raise ValueError('Нужно от 1 до 1000 строк')
        if not set(incoming.label).issubset(LABELS): raise ValueError('Неизвестная категория')
        if any(incoming.text.astype(str).str.strip().str.len()<8): raise ValueError('Описание должно содержать не менее 8 символов')
        if any(incoming.text.astype(str).str.len()>5000): raise ValueError('Описание не должно превышать 5000 символов')
        if any(incoming.text.astype(str).map(lambda value: len(re.findall(r'[а-яёa-z0-9]',value.lower())) < 3)):
            raise ValueError('Описание должно содержать не менее трёх букв или цифр')
        if 'scenario_group' not in incoming: incoming['scenario_group']=['upload-'+str(i) for i in range(len(incoming))]
        if 'source' not in incoming: incoming['source']='Загруженный CSV; происхождение не проверено'
        incoming=incoming[['text','label','scenario_group','source']]
        if any(incoming.scenario_group.astype(str).str.len()>200) or any(incoming.source.astype(str).str.len()>500):
            raise ValueError('Слишком длинные scenario_group или source')
        with lock:
            incoming.to_csv(model.data,mode='a',index=False,header=False,encoding='utf-8')
        return {'added':len(incoming),'message':'Примеры добавлены. Нажмите «Переобучить модель».'}
    except (ValueError,UnicodeDecodeError,pd.errors.ParserError) as exc: raise HTTPException(422,str(exc))

@app.post('/api/analyze')
def analyze(payload: IncidentIn):
    data=payload.model_dump()
    return repo.create(data,build_analysis(data))

@app.put('/api/incidents/{ident}/payload')
def correct_payload(ident:int,payload:IncidentIn):
    item=incident(ident)
    if item['status'] in STATUSES[2:]: raise HTTPException(422,'Утверждённый случай нельзя исправить')
    data=payload.model_dump()
    analysis=build_analysis(data)
    import json
    from .service import now
    with repo.db() as db:
        db.execute('UPDATE incidents SET payload=?,analysis=?,updated_at=? WHERE id=?',(json.dumps(data,ensure_ascii=False),json.dumps(analysis,ensure_ascii=False),now(),ident))
        db.execute('DELETE FROM documents WHERE incident_id=?',(ident,))
        repo.log(db,ident,'Сведения исправлены','Анализ и рекомендации пересчитаны')
    repo.invalidate_routing(ident)
    return incident(ident)

@app.get('/api/incidents')
def incidents(): return repo.list_incidents()

@app.get('/api/incidents/{ident}')
def get_incident(ident:int): return incident(ident)

@app.post('/api/incidents/{ident}/routing/select')
def select_routing(ident:int,body:RoutingSelectionIn):
    item=incident(ident)
    if item['status'] in STATUSES[2:]: raise HTTPException(422,'Утверждённый случай нельзя изменить')
    if not body.acknowledged: raise HTTPException(422,'Подтвердите ознакомление с ограничениями расчёта')
    try: result=calculate_route(body.plan)
    except (ValueError,KeyError) as exc: raise HTTPException(422,'Некорректные данные графа или маршрута: '+str(exc)) from exc
    if result['status']!='proposed' or body.option_index>=len(result['options']):
        raise HTTPException(409,'Выбранный вариант недоступен')
    option=result['options'][body.option_index]
    stop_names={stop.id:stop.name for stop in body.plan.stops}
    routing={'route_name':body.route_name,'graph_version':body.graph_version,'option_index':body.option_index,
             'option':option,'blocked_edge_ids':body.plan.blocked_edge_ids,
             'original_edge_ids':body.plan.original_edge_ids or [],
             'served_stop_names':[stop_names[s] for s in option['served_stops']],
             'skipped_stop_names':[stop_names[s] for s in option['skipped_stops']],
             'constraints_acknowledged':True,'source':'© OpenStreetMap contributors, ODbL 1.0; учебный сценарий, не данные действующего маршрута'}
    return safe(repo.save_routing,ident,routing)

@app.put('/api/incidents/{ident}/decision')
def update_decision(ident:int,body:DecisionIn):
    incident(ident)
    return safe(repo.update_decision,ident,body.model_dump())

@app.post('/api/incidents/{ident}/status')
def status(ident:int,body:StatusIn):
    incident(ident)
    return safe(repo.transition,ident,body.status)

@app.get('/api/incidents/{ident}/documents')
def documents(ident:int):
    item=incident(ident)
    result=[]
    for kind,title in KINDS.items():
        allowed=kind!='driver' or driver_allowed(item)
        result.append({'kind':kind,'title':title,'available':allowed,'body':(repo.document_override(ident,kind) or render(item,kind)) if allowed else None})
    return result

@app.put('/api/incidents/{ident}/documents/{kind}')
def update_doc(ident:int,kind:str,body:DocIn):
    item=incident(ident)
    if kind not in KINDS: raise HTTPException(404,'Документ не найден')
    if kind=='driver' and not driver_allowed(item): raise HTTPException(422,'Трасса и остановки не подтверждены')
    safe(repo.save_document,ident,kind,body.body)
    return {'saved':True}

@app.delete('/api/incidents/{ident}/documents/{kind}')
def reset_doc(ident:int,kind:str):
    incident(ident)
    if kind not in KINDS: raise HTTPException(404,'Документ не найден')
    repo.reset_document(ident,kind)
    return {'reset':True}

@app.get('/api/incidents/{ident}/documents/{kind}/download')
def download(ident:int,kind:str):
    item=incident(ident)
    body=safe(render,item,kind)
    body=repo.document_override(ident,kind) or body
    filename=f'marshrut-doc-{ident}-{kind}.docx'
    return Response(docx_bytes(body,kind),media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':f'attachment; filename="{filename}"'})

@app.post('/api/incidents/{ident}/simulate-delivery')
def simulate(ident:int):
    item=incident(ident)
    if item['status']!='Готово к доведению': raise HTTPException(422,'Сначала доведите статус до «Готово к доведению»')
    with repo.db() as db: repo.log(db,ident,'Локальная симуляция отправки','Внешняя отправка не выполнялась')
    return {'message':'Локальная симуляция завершена. Документы никуда не отправлены.'}

# The distributable includes the Vite build. FastAPI serves it on the same
# origin as /api, so an operator can run the packaged application without Node.
FRONTEND_DIST=BASE.parent/'frontend'/'dist'

@app.get('/map-config.js',include_in_schema=False)
def map_config():
    configured=FRONTEND_DIST/'map-config.js'
    key=os.environ.get('YANDEX_MAPS_API_KEY','')
    body=configured.read_text(encoding='utf-8') if configured.is_file() else f"window.MARSHRUT_DOC_YANDEX_KEY = {key!r};\n"
    return Response(body,media_type='text/javascript',headers={'Cache-Control':'no-store'})

if (FRONTEND_DIST/'index.html').is_file():
    app.mount('/', StaticFiles(directory=FRONTEND_DIST, html=True), name='frontend')
