import type {Payload,Decision,Incident,ModelInfo,Doc,RoutingDemo,RoutingPlan,RoutingResult} from './types';

const REQUEST_TIMEOUT_MS=15_000;

async function request<T>(url:string,options:RequestInit={}):Promise<T>{
 const method=options.method??'GET';
 const attempts=method==='GET'?2:1;
 for(let attempt=0;attempt<attempts;attempt++){
  const controller=new AbortController();
  const timeout=window.setTimeout(()=>controller.abort(),REQUEST_TIMEOUT_MS);
  let receivedResponse=false;
  try{
   const response=await fetch('/api'+url,{...options,signal:controller.signal});
   receivedResponse=true;
   if(!response.ok){
    let body:{detail?:unknown}|undefined;
    try{body=await response.json() as {detail?:unknown}}catch{/* The status is still useful. */}
    throw new Error(typeof body?.detail==='string'?body.detail:`Ошибка HTTP ${response.status}`);
   }
   return await response.json() as T;
  }catch(error){
   if(error instanceof DOMException&&error.name==='AbortError')throw new Error('Сервер не ответил за 15 секунд. Повторите запрос.');
   if(receivedResponse||attempt+1===attempts)throw error;
  }finally{window.clearTimeout(timeout)}
 }
 throw new Error('Не удалось выполнить запрос.');
}

const json=(body:unknown)=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
export const api={model:()=>request<ModelInfo>('/model'),train:()=>request<ModelInfo>('/model/train',{method:'POST'}),list:()=>request<Incident[]>('/incidents'),get:(id:number)=>request<Incident>(`/incidents/${id}`),analyze:(p:Payload)=>request<Incident>('/analyze',json(p)),correct:(id:number,p:Payload)=>request<Incident>(`/incidents/${id}/payload`,{...json(p),method:'PUT'}),decision:(id:number,d:Decision)=>request<Incident>(`/incidents/${id}/decision`,{...json(d),method:'PUT'}),status:(id:number,status:string)=>request<Incident>(`/incidents/${id}/status`,json({status})),docs:(id:number)=>request<Doc[]>(`/incidents/${id}/documents`),saveDoc:(id:number,kind:string,body:string)=>request<{saved:boolean}>(`/incidents/${id}/documents/${kind}`,{...json({body}),method:'PUT'}),resetDoc:(id:number,kind:string)=>request<{reset:boolean}>(`/incidents/${id}/documents/${kind}`,{method:'DELETE'}),simulate:(id:number)=>request<{message:string}>(`/incidents/${id}/simulate-delivery`,{method:'POST'}),routingDemo:()=>request<RoutingDemo>('/routing/demo'),planRoute:(plan:RoutingPlan)=>request<RoutingResult>('/routing/plan',json(plan)),selectRoute:(id:number,plan:RoutingPlan,option_index:number,route_name:string,graph_version:string)=>request<Incident>(`/incidents/${id}/routing/select`,json({plan,option_index,route_name,graph_version,acknowledged:true})),upload:(file:File)=>{const form=new FormData();form.append('file',file);return request<{added:number;message:string}>('/model/examples',{method:'POST',body:form})}};
