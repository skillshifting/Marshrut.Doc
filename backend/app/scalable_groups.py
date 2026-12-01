"""Bounded-memory grouping for training. Exact duplicates and declared scenario
families are grouped. Large sets use a representative sample for near-duplicate
checks; this is approximate and must be disclosed in model metadata.
"""
import re
from collections import defaultdict
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

def groups(frame, threshold=.78, batch=128, representatives=4):
    texts=[' '.join(re.findall(r'[а-яёa-z0-9]+',str(t).lower())) for t in frame.text]
    parent=list(range(len(texts)))
    def root(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]; i=parent[i]
        return i
    def merge(a,b):
        a,b=root(a),root(b)
        if a!=b: parent[max(a,b)]=min(a,b)
    declared,exact={},{}
    for i,(_,row) in enumerate(frame.iterrows()):
        g=str(row.get('scenario_group','')).strip()
        if g and g.lower()!='nan':
            if g in declared: merge(i,declared[g])
            else: declared[g]=i
        t=texts[i]
        if t in exact: merge(i,exact[t])
        else: exact[t]=i
    # Generated examples have shared family labels; comparing every template
    # permutation is both expensive and creates transitive context-only merges.
    # Near-duplicate screening between families is approximate, not proof of independence.
    members=defaultdict(list)
    for i in range(len(texts)): members[root(i)].append(i)
    ids=[]
    for group in members.values():
        if len(texts)<=2000 or len(group)<=representatives: ids.extend(group)
        else: ids.extend(group[round(k*(len(group)-1)/(representatives-1))] for k in range(representatives))
    if ids and any(len(texts[i])>=3 for i in ids):
        matrix=TfidfVectorizer(analyzer='char',ngram_range=(3,5)).fit_transform([texts[i] for i in ids])
        for start in range(0,len(ids),batch):
            sim=cosine_similarity(matrix[start:start+batch],matrix,dense_output=False).tocoo()
            for r,c,v in zip(sim.row,sim.col,sim.data):
                a=start+r
                if c>=a or v<threshold: continue
                # On a large template corpus, use declared families for distinct
                # scenarios; only exact duplicates were merged across families.
                # Preserve the original near-duplicate behavior for small datasets.
                if len(texts)<=2000: merge(ids[a],ids[c])
                else:
                    ga=str(frame.iloc[ids[a]].get('scenario_group',''))
                    gb=str(frame.iloc[ids[c]].get('scenario_group',''))
                    if not (ga.startswith('v2-family-') and gb.startswith('v2-family-')): merge(ids[a],ids[c])
    return [root(i) for i in range(len(texts))]
