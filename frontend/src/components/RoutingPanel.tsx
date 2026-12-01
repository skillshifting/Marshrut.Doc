import {useEffect,useMemo,useState} from 'react';
import {AlertTriangle,Check,Route as RouteIcon} from 'lucide-react';
import {api} from '../api';
import type {Incident,RoutingDemo,RoutingPlan,RoutingResult} from '../types';
import {Badge,Button,Card,CardContent,CardHeader,Input} from './ui';

const colors=['#176b87','#778d96','#9a7b55'];

function NetworkMap({demo,result,selected}:{demo:RoutingDemo;result:RoutingResult|null;selected:number}){
 const points=Object.values(demo.nodes);const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
 const minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
 const xy=(id:string)=>{const [lon,lat]=demo.nodes[id];return [28+(lon-minX)/(maxX-minX||1)*644,252-(lat-minY)/(maxY-minY||1)*214]};
 const optionEdges=new Map<string,number>();result?.options.forEach((o,i)=>o.edge_ids.forEach(id=>{if(!optionEdges.has(id))optionEdges.set(id,i)}));
 return <div className="routing-map"><svg viewBox="0 0 700 280" role="img" aria-label="Схема исходной трассы, перекрытий и вариантов объезда">
  <rect width="700" height="280" fill="var(--map-surface)"/>
  {demo.edges.map(edge=>{const [x1,y1]=xy(edge.u),[x2,y2]=xy(edge.v);const blocked=demo.blocked_edge_ids.includes(edge.id);const oi=optionEdges.get(edge.id);const onSelected=result?.options[selected]?.edge_ids.includes(edge.id);const original=demo.original_edge_ids?.includes(edge.id);const stroke=blocked?'#c23934':onSelected?colors[0]:oi!==undefined?colors[Math.min(oi,2)]:original?'#87949a':'#cbd2d5';return <line key={edge.id} x1={x1} y1={y1} x2={x2} y2={y2} stroke={stroke} strokeWidth={blocked||onSelected?7:original||oi!==undefined?4:2} strokeLinecap="round"/>})}
  {demo.stops.map(stop=>{const [x,y]=xy(stop.node);return <g key={stop.id}><circle cx={x} cy={y} r="7" fill="var(--card)" stroke="#176b87" strokeWidth="3"/><text x={x} y={y-12} textAnchor="middle" fill="var(--ink)" fontSize="11">{stop.name}</text></g>})}
 </svg><div className="routing-legend"><span><i className="route-gray"/>Исходная трасса</span><span><i className="route-red"/>Перекрыто</span><span><i className="route-blue"/>Выбранный вариант</span></div></div>
}

export function RoutingPanel({item,onUpdate,onNext,notify}:{item:Incident;onUpdate:(x:Incident)=>void;onNext:()=>void;notify:(s:string)=>void}){
 const [demo,setDemo]=useState<RoutingDemo|null>(null);const [result,setResult]=useState<RoutingResult|null>(null);const [selected,setSelected]=useState(0);const [busy,setBusy]=useState(false);
 useEffect(()=>{api.routingDemo().then(data=>setDemo({...data,active_vehicles:item.payload.active_vehicles??data.active_vehicles,reserve_vehicles:item.payload.reserve_vehicles,blocked_edge_ids:item.payload.affected_edge_ids.length?item.payload.affected_edge_ids:data.blocked_edge_ids})).catch(e=>notify(e.message))},[item.id]);
 const plan=useMemo<RoutingPlan|null>(()=>{if(!demo)return null;const {name:_,attribution:__,graph_version:___,...value}=demo;return value},[demo]);
 const stopNames=useMemo(()=>new Map(demo?.stops.map(s=>[s.id,s.name])??[]),[demo]);
 const update=(patch:Partial<RoutingDemo>)=>{if(demo){setDemo({...demo,...patch});setResult(null)}};
 const calculate=async()=>{if(!plan)return;setBusy(true);try{const next=await api.planRoute(plan);setResult(next);setSelected(0);if(next.status!=='proposed')notify(next.message)}catch(e){notify((e as Error).message)}finally{setBusy(false)}};
 const apply=async()=>{if(!plan||!result?.options[selected])return;setBusy(true);try{const updated=await api.selectRoute(item.id,plan,selected,demo!.name,demo!.graph_version);onUpdate(updated);notify('Вариант сохранён в истории происшествия и добавлен в черновик решения');onNext()}catch(e){notify((e as Error).message)}finally{setBusy(false)}};
 if(!demo)return <Card><CardContent className="py-8 text-center text-muted">Загрузка локального графа…</CardContent></Card>;
 return <div className="space-y-4">
  <div className="notice"><b>Учебный сценарий на реальном дорожном графе Москвы.</b> {demo.attribution}. Остановки используются как учебные контрольные точки и сценарий не является данными действующего маршрута. Результат требует проверки специалистом.</div>
  <Card><CardHeader><div className="flex items-start justify-between gap-3"><div><div className="eyebrow">РАСЧЁТ / ИСХОДНЫЕ УСЛОВИЯ</div><h2 className="section-title">{demo.name}</h2></div><Badge tone="amber">{demo.graph_version}</Badge></div></CardHeader><CardContent>
   <div className="grid gap-4 sm:grid-cols-3 mb-4"><label className="field"><span>Исправных машин</span><Input type="number" min={0} max={1000} value={demo.active_vehicles} onChange={e=>update({active_vehicles:Number(e.target.value)})}/></label><label className="field"><span>Резервных машин</span><Input type="number" min={0} max={1000} value={demo.reserve_vehicles} onChange={e=>update({reserve_vehicles:Number(e.target.value)})}/></label><label className="field"><span>Направление</span><Input value={item.payload.direction||'К конечной'} readOnly/></label></div>
   <p className="field-label mb-2">Перекрытые участки</p><div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 mb-4">{demo.edges.filter(e=>demo.original_edge_ids?.includes(e.id)).map(edge=><label key={edge.id} className="route-edge-check"><input type="checkbox" checked={demo.blocked_edge_ids.includes(edge.id)} onChange={e=>update({blocked_edge_ids:e.target.checked?[...demo.blocked_edge_ids,edge.id]:demo.blocked_edge_ids.filter(id=>id!==edge.id)})}/><span><b>{edge.street}</b><small>{edge.id} · {edge.meters} м</small></span></label>)}</div>
   <NetworkMap demo={demo} result={result} selected={selected}/><p className="text-[11px] text-muted mt-2">Локальная схема доступна без интернета. Место происшествия выбирается на сохранённой интеграции с Яндекс.Картами.</p>
   <Button className="mt-4" disabled={busy} onClick={calculate}><RouteIcon size={16}/>{busy?'Расчёт…':'Рассчитать варианты'}</Button>
  </CardContent></Card>
  {result&&result.status!=='proposed'&&<div className="rounded border border-warning-border bg-warning-bg p-4 text-warning flex gap-3"><AlertTriangle/><div><b>{result.status==='no_vehicles'?'Нет исправного транспорта':'Допустимый объезд не найден'}</b><p className="mb-0 mt-1 text-sm">{result.message}</p></div></div>}
  {result?.status==='proposed'&&<Card><CardHeader><h2 className="section-title">Сравнение вариантов</h2><p className="text-sm text-muted">Рекомендован вариант 1: сначала сохранены остановки, затем минимизированы время и длина.</p></CardHeader><CardContent className="space-y-2">{result.options.map((option,i)=><button key={i} className={`routing-option ${selected===i?'selected':''}`} onClick={()=>setSelected(i)}><span className="routing-option-index">{i+1}</span><span><b>{option.street_sequence.join(' → ')||option.edge_ids.join(' → ')}</b><small>{(option.distance_m/1000).toFixed(2)} км · {option.travel_minutes} мин · интервал {option.estimated_headway_minutes??'нет данных'} мин</small><small>Сохранено остановок: {option.served_stops.length}; пропущено: {option.skipped_stops.length}{option.skipped_stops.length?` (${option.skipped_stops.map(id=>stopNames.get(id)).join(', ')})`:''}</small></span>{selected===i&&<Check size={18}/>}</button>)}<div className="notice mt-4">Ограничения: проверить обратное направление, повороты, габариты, остановочные площадки и актуальность перекрытия. Изменение не вступает в силу до согласования.</div><Button disabled={busy} onClick={apply}>Применить к черновику решения</Button></CardContent></Card>}
 </div>
}
