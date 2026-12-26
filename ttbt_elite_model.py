from pathlib import Path
import json
from ttbt_v3 import archive, rows


def train():
    import catboost as cb
    import numpy as np
    import tempfile
    matches,detail,files = archive(sorted(Path('data').glob('tt-elite-series-202[2-5].csv')))
    ref = json.loads(Path('reports/v3.json').read_text())
    if files!=ref['files'] or cb.__version__!=ref['catboost']:
        raise ValueError('V3 source mismatch')
    train = [(m.y,x[:20]) for m,x,_,_ in rows([m for m in matches if m.day.year<=2023],detail)]
    X = np.array([x for _,x in train])
    y = np.array([v for v,_ in train])
    model = cb.CatBoostClassifier(iterations=140,depth=5,learning_rate=.055,
        random_seed=42,thread_count=4,verbose=False,allow_writing_files=False)
    model.fit(np.vstack([X,-X]),np.r_[y,1-y])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'tmp.json'
        model.save_model(str(path),format='json')
        raw = json.loads(path.read_text())
    assert raw['scale_and_bias']==[1,[0]]
    trees = [[[[s['float_feature_index'],s['border']] for s in t['splits']],t['leaf_values']]
             for t in raw['oblivious_trees']]
    probe = X[::17]
    expected = (1+model.predict_proba(probe)[:,1]-model.predict_proba(-probe)[:,1])/2
    assert max(abs(p-infer(x,trees)) for x,p in zip(probe,expected))<1e-10
    Path('reports/elite-v3-01.json').write_text(json.dumps(trees,separators=(',',':')))


def infer(x,trees):
    from struct import pack,unpack
    from ttbt import logistic
    values = unpack('20f',pack('20f',*x[:20]))
    def side(sign):
        return logistic(sum(leaves[sum(1<<j for j,(i,b) in enumerate(splits) if sign*values[i]>b)]
                            for splits,leaves in trees))
    return (1+side(1)-side(-1))/2


if __name__=='__main__':
    train()
