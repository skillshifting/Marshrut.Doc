"""Offline routing core for a directed graph of verified bus-accessible roads.
Coordinates, travel times and restrictions must be supplied by a data provider.
This module never approves an operational decision.
"""
from dataclasses import dataclass
from heapq import heappush, heappop
from itertools import combinations
from math import ceil, isfinite

@dataclass(frozen=True)
class Edge:
    id: str
    u: str
    v: str
    meters: float
    seconds: float
    bus_allowed: bool = True
    street: str = ''

@dataclass(frozen=True)
class Stop:
    id: str
    node: str
    name: str

class RoadGraph:
    def __init__(self, nodes, edges):
        # nodes: {id: [longitude, latitude]}, EPSG:4326
        self.nodes = dict(nodes)
        self.edges = {}
        self.adj = {n: [] for n in self.nodes}
        for n, coord in self.nodes.items():
            if len(coord) != 2 or not all(isfinite(x) for x in coord) or not (-180 <= coord[0] <= 180 and -90 <= coord[1] <= 90):
                raise ValueError(f'Некорректная геометрия узла: {n}')
        for e in edges:
            if e.id in self.edges or e.u not in self.nodes or e.v not in self.nodes:
                raise ValueError('Некорректное или повторное ребро')
            if not all(isfinite(x) and x > 0 for x in (e.meters,e.seconds)):
                raise ValueError('Длина и время должны быть положительными')
            self.edges[e.id] = e
            if e.bus_allowed:
                self.adj[e.u].append(e)

    def shortest(self, start, end, blocked):
        if start not in self.nodes or end not in self.nodes:
            raise ValueError('Неизвестный узел')
        dist, prev, heap = {start: 0.0}, {}, [(0.0,start)]
        while heap:
            cost,u = heappop(heap)
            if cost != dist[u]: continue
            if u == end:
                path = []
                while u != start:
                    e = prev[u]; path.append(e); u = e.u
                return list(reversed(path))
            for e in self.adj[u]:
                if e.id in blocked: continue
                score = cost+e.seconds
                if score < dist.get(e.v,float('inf')):
                    dist[e.v] = score; prev[e.v] = e; heappush(heap,(score,e.v))
        return None

    def through(self, stops, blocked):
        result=[]
        for a,b in zip(stops,stops[1:]):
            segment=self.shortest(a.node,b.node,blocked)
            if segment is None: return None
            result.extend(segment)
        return result

    def plan(self, stops, blocked_edge_ids, active_vehicles, reserve_vehicles=0,
             original_edge_ids=None, return_seconds=None, layover_seconds=0,
             skippable_stop_ids=(), max_skipped=1, max_options=3):
        """Plans one direction. Active vehicles exclude failed vehicles.
        Return leg and terminal layover are separate verified inputs; headway is an estimate.
        Stop skipping is only considered for explicitly listed interior stops.
        """
        stops=list(stops); blocked=set(blocked_edge_ids); skippable=set(skippable_stop_ids)
        if len(stops)<2 or len({s.id for s in stops})!=len(stops):
            raise ValueError('Нужны минимум две остановки с уникальными идентификаторами')
        if any(s.node not in self.nodes for s in stops): raise ValueError('Остановка отсутствует в графе')
        if not blocked <= self.edges.keys(): raise ValueError('Неизвестный перекрытый участок')
        if not skippable <= {s.id for s in stops[1:-1]}: raise ValueError('Пропуск конечных или неизвестных остановок запрещен')
        if any(type(n) is not int or n<0 for n in (active_vehicles,reserve_vehicles)): raise ValueError('Некорректный выпуск')
        if not 0 <= max_skipped <= 2 or not 1 <= max_options <= 10 or len(skippable)>20: raise ValueError('Некорректные параметры поиска')
        if (return_seconds is not None and (not isfinite(return_seconds) or return_seconds<0)) or not isfinite(layover_seconds) or layover_seconds<0: raise ValueError('Некорректное время оборота')
        available=active_vehicles+reserve_vehicles
        if not available:
            return {'status':'no_vehicles','options':[], 'message':'Нет исправного транспорта. Объезд не восстановит обслуживание; требуется отдельное решение диспетчера.'}
        if original_edge_ids is None:
            baseline = self.through(stops,set())
            baseline_source='расчетная трасса без перекрытий; не подтвержденный исходный маршрут'
        else:
            baseline=[self.edges[e] for e in original_edge_ids]
            if not baseline or baseline[0].u!=stops[0].node or baseline[-1].v!=stops[-1].node or any(not e.bus_allowed for e in baseline) or any(a.v!=b.u for a,b in zip(baseline,baseline[1:])):
                raise ValueError('Исходная трасса не является связным автобусным путем между конечными')
            path_nodes=[baseline[0].u]+[e.v for e in baseline]
            pos=0
            for s in stops:
                try: pos=path_nodes.index(s.node,pos)
                except ValueError: raise ValueError('Исходная трасса не обслуживает остановки в заданном порядке') from None
            baseline_source='предоставленная исходная трасса'
        base_sec=None if baseline is None else sum(e.seconds for e in baseline)
        base_m=None if baseline is None else sum(e.meters for e in baseline)
        options=[]; seen=set()
        for n in range(min(max_skipped,len(skippable))+1):
            for skip_tuple in combinations(sorted(skippable),n):
                skip=set(skip_tuple); kept=[s for s in stops if s.id not in skip]
                first=self.through(kept,blocked)
                if first is None: continue
                # Diversify by excluding one edge of the first solution, capped for runtime.
                variants=[first]
                unique_ids=list(dict.fromkeys(e.id for e in first))
                stride=max(1,ceil(len(unique_ids)/24))
                for e_id in unique_ids[::stride]:
                    alt=self.through(kept,blocked|{e_id})
                    if alt is not None: variants.append(alt)
                for path in variants:
                    key=(tuple(e.id for e in path),tuple(skip_tuple))
                    if key in seen: continue
                    seen.add(key)
                    sec=sum(e.seconds for e in path); meters=sum(e.meters for e in path)
                    coords=[self.nodes[kept[0].node]]+[self.nodes[e.v] for e in path]
                    headway=None if return_seconds is None else (sec+return_seconds+layover_seconds)/available/60
                    options.append({'edge_ids':list(key[0]),'geometry':{'type':'LineString','coordinates':coords},
                        'street_sequence':[e.street for i,e in enumerate(path) if e.street and (i==0 or e.street!=path[i-1].street)],
                        'served_stops':[s.id for s in kept],'skipped_stops':list(skip_tuple),
                        'distance_m':round(meters,1),'travel_minutes':round(sec/60,1),
                        'extra_minutes':None if base_sec is None else round((sec-base_sec)/60,1),
                        'extra_distance_m':None if base_m is None else round(meters-base_m,1),
                        'estimated_headway_minutes':None if headway is None else round(headway,1),
                        'requires_confirmation':True,'score':(len(skip),sec,meters)})
        options.sort(key=lambda x:x['score'])
        for x in options: x.pop('score')
        return {'status':'proposed' if options else 'no_path','options':options[:max_options],
            'baseline_source':baseline_source,'available_vehicles':available,
            'reserve_vehicles':reserve_vehicles,'requires_confirmation':True,
            'message':'Расчетные варианты требуют проверки габаритов, поворотов, остановок, обратной трассы и безопасности.' if options else 'В заданном графе нет допустимого пути. Требуется отдельное решение диспетчера.'}
