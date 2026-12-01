"""Routing planner API and self-contained dispatcher UI."""
from io import BytesIO
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from .routing import RoadGraph, Edge, Stop

router=APIRouter(tags=['routing'])
DEMO=Path(__file__).resolve().parents[1]/'data'/'routing_demo.json'
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
class EdgeIn(Strict):
    id: str
    u: str
    v: str
    meters: float = Field(gt=0)
    seconds: float = Field(gt=0)
    bus_allowed: bool
    street: str = ''
class StopIn(Strict):
    id: str
    node: str
    name: str
class PlanIn(Strict):
    nodes: dict[str,tuple[float,float]] = Field(min_length=2,max_length=10000)
    edges: list[EdgeIn] = Field(min_length=1,max_length=30000)
    stops: list[StopIn] = Field(min_length=2,max_length=100)
    blocked_edge_ids: list[str] = Field(default_factory=list,max_length=1000)
    original_edge_ids: list[str] | None = Field(default=None,max_length=10000)
    active_vehicles: int = Field(ge=0,le=1000,strict=True)
    reserve_vehicles: int = Field(default=0,ge=0,le=1000,strict=True)
    return_seconds: float | None = Field(default=None,ge=0)
    layover_seconds: float = Field(default=0,ge=0)
    skippable_stop_ids: list[str] = Field(default_factory=list,max_length=10)
    max_skipped: int = Field(default=1,ge=0,le=1)
    max_options: int = Field(default=3,ge=1,le=3)
class ExportIn(Strict):
    plan: PlanIn
    option_index: int = Field(ge=0,le=2,strict=True)
    route_name: str = Field(min_length=1,max_length=200)
    incident: str = Field(default='',max_length=2000)
    graph_source: str = Field(default='Пользовательские данные, не проверены',max_length=200)
    acknowledged: bool

def calculate(data: PlanIn):
    graph=RoadGraph(data.nodes,[Edge(**e.model_dump()) for e in data.edges])
    options=data.model_dump(exclude={'nodes','edges','stops'})
    return graph.plan([Stop(**s.model_dump()) for s in data.stops],**options)

@router.get('/api/routing/demo')
def demo(): return FileResponse(DEMO,media_type='application/json')
@router.post('/api/routing/plan')
def plan(data: PlanIn):
    try:
        return calculate(data)
    except (ValueError,KeyError) as exc:
        raise HTTPException(422,'Некорректные данные графа или маршрута: '+str(exc)) from exc
@router.post('/api/routing/document')
def document(data: ExportIn):
    if not data.acknowledged: raise HTTPException(422,'Подтвердите ознакомление с ограничениями расчета')
    result=plan(data.plan)
    if result['status']!='proposed' or data.option_index>=len(result['options']):
        raise HTTPException(409,'Выбранный вариант недоступен')
    option=result['options'][data.option_index]
    from docx import Document
    doc=Document()
    doc.add_heading('Маршрут.Док | Проект решения',0)
    doc.add_paragraph('ЧЕРНОВИК — не является распоряжением о выпуске или изменении маршрута. Нужна проверка диспетчером и согласование.')
    doc.add_heading(data.route_name,1)
    doc.add_paragraph('Источник графа: '+data.graph_source)
    doc.add_paragraph('Происшествие: '+(data.incident or 'Не указано'))
    doc.add_paragraph('Перекрытые участки (ID): '+(', '.join(data.plan.blocked_edge_ids) or 'нет'))
    doc.add_heading('Предлагаемая трасса',2)
    doc.add_paragraph(' → '.join(option['street_sequence']) or 'См. идентификаторы ребер')
    doc.add_paragraph('Ребра: '+', '.join(option['edge_ids']))
    names={s.id:s.name for s in data.plan.stops}
    doc.add_paragraph('Обслуживаемые остановки: '+', '.join(names[s] for s in option['served_stops']))
    doc.add_paragraph('Пропускаемые остановки: '+(', '.join(names[s] for s in option['skipped_stops']) or 'нет'))
    table=doc.add_table(rows=0,cols=2); table.style='Table Grid'
    for key,val in [('Длина, км',f"{option['distance_m']/1000:.2f}"),('Время прямого рейса, мин',str(option['travel_minutes'])),('Изменение времени, мин',str(option['extra_minutes'] if option['extra_minutes'] is not None else 'нет данных')),('Исправный выпуск',str(data.plan.active_vehicles)),('Резерв',str(data.plan.reserve_vehicles)),('Расчетный интервал, мин',str(option['estimated_headway_minutes'] if option['estimated_headway_minutes'] is not None else 'нет данных'))]:
        cells=table.add_row().cells; cells[0].text=key; cells[1].text=val
    doc.add_paragraph(result['message'])
    doc.add_paragraph('Отметка ответственного специалиста: ____________________')
    out=BytesIO(); doc.save(out); out.seek(0)
    return StreamingResponse(out,media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':'attachment; filename="route-draft.docx"'})
