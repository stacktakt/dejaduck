"""Real DuckDB executions. Only the fixture location differs between disk and S3."""
import os,contextlib,hashlib,json,time,tempfile
from pathlib import Path
import duckdb
root=Path(__file__).resolve().parent
assert __debug__ and duckdb.__version__=='2.0.1'
def sha(x):return hashlib.sha256(x).hexdigest()
def module(mode):
    return Path(os.environ.get('PATH_'+mode.upper(),root/mode/'stacktakt_optimizer.duckdb_extension')).resolve()
modes=['stock','expanded','shared']
pins={m:sha(module(m).read_bytes()) for m in modes[1:]}
assert pins==json.loads((root/'pins.json').read_text())
files={f:sha((root/f).read_bytes()) for f in ['bi.sql','slices.sql','fixture.sql','verify.py','pins.json']}
suites={f:(root/(f+'.sql')).read_text().splitlines() for f in ('bi','slices')}
assert len(suites['bi'])==16 and len(set(suites['slices']))==40
remote='CODEBUILD_BUILD_ID' in os.environ
if remote:
    import boto3
    b=os.environ['FIXTURES']
    assert os.environ['APPROVED_BUCKET']==b and os.environ['AWS_REGION']=='us-west-2'
    uid=os.environ['CODEBUILD_BUILD_ID'].split(':')[-1]
    path=f's3://{b}/runs/data/{uid}/data/'
else:path='files/'
with duckdb.connect() as c:
    for ext in ['httpfs','aws','ducklake'] if remote else ['ducklake']:
        if remote:c.execute('INSTALL '+ext)
        c.execute('LOAD '+ext)
    versions=dict(c.execute("SELECT extension_name,extension_version FROM duckdb_extensions() WHERE loaded").fetchall())
@contextlib.contextmanager
def connect(m):
    with duckdb.connect(config={'threads':2,'memory_limit':'4GB','allow_unsigned_extensions':m!='stock'}) as c:
        c.execute('LOAD ducklake;SET enable_progress_bar=false;SET enable_external_file_cache=true')
        if remote:
            c.execute(f"LOAD httpfs; LOAD aws; CREATE TEMPORARY SECRET x (TYPE s3, PROVIDER credential_chain, REGION 'us-west-2', SCOPE '{path}')")
        if m!='stock':
            c.execute("LOAD '"+str(module(m)).replace("'","''")+"'")
        c.execute(f"ATTACH 'ducklake:meta.db' AS lake (DATA_PATH '{path}'); USE lake")
        if m!='stock':
            mode='shared' if m=='shared' else 'expanded'
            c.execute(f"SET stacktakt_optimizer_tables='lake.mart.sales,lake.mart.segments'; SET stacktakt_optimizer_mode='{mode}'; SET stacktakt_optimizer_scope='session'; SET stacktakt_optimizer_trace=true")
        yield c
rows=[]; refs={};requests=0
with tempfile.TemporaryDirectory() as td,contextlib.chdir(td):
    with connect('stock') as c:
        c.execute('CREATE SCHEMA mart')
        c.execute((root/'fixture.sql').read_text())
        assert c.execute("FROM mart.sales SELECT count(*)").fetchone()[0]==1000000
    for suite,sql in suites.items():
        for rep in range(4 if remote else 1):
            for m in modes[rep%3:]+modes[:rep%3]:
                with connect(m) as c,tempfile.TemporaryFile() as log:
                    c.execute("CALL enable_logging('HTTP')")
                    for phase in ['first','repeat']:
                        c.execute('CALL truncate_duckdb_logs()')
                        log.seek(0);log.truncate();fd=os.dup(2)
                        os.dup2(log.fileno(),2)
                        try:
                            start=time.perf_counter();cpu=time.process_time()
                            answers=[]
                            for i,q in enumerate(sql):
                                result=c.execute(q)
                                schema=[(d[0],str(d[1])) for d in result.description]
                                data=result.fetchall()
                                digest=sha(repr((schema,data)).encode())
                                assert refs.setdefault((suite,i),digest)==digest,(suite,m,i)
                                answers.append(digest)
                            wall=time.perf_counter()-start;cpu=time.process_time()-cpu
                        finally:
                            os.dup2(fd,2);os.close(fd)
                        log.seek(0);events=log.read().decode().splitlines()
                        counts={x:events.count('STACKTAKT '+x) for x in ['hit','range_hit','rollup_hit','exact_hit','fill','exact_fill','skip','exact_skip']}
                        net=c.execute("""select request.type, response.status,try_cast(coalesce(response.headers['Content-Length'],response.headers['content-length']) AS BIGINT) from duckdb_logs_parsed('HTTP')""").fetchall()
                        sizes=[n for k,status,n in net if k=='GET' and status and status.endswith(('_200','_206'))]
                        assert None not in sizes
                        requests+=len(net)
                        assert requests<200000
                        if remote and phase=='first':assert sum(sizes)>0
                        rows.append(dict(suite=suite,rep=rep,mode=m,phase=phase,wall=wall,cpu=cpu,gets=len(sizes),bytes=sum(sizes),responses=len(net),outputs=answers,**counts))
                        print('ROW',len(rows),suite,m,phase,round(wall,3),counts['hit'],counts['exact_hit'],counts['range_hit'],counts['rollup_hit'],requests,flush=True)
payload=json.dumps(dict(remote=remote,engine=duckdb.__version__,pins=pins,inputs=files,versions=versions,rows=rows,binary=pins['shared'],case='bi'))
if remote:boto3.client('s3').put_object(Bucket=b,Key='runs/data/'+uid+'/results.json',Body=payload.encode())
else:Path(os.environ.get('LOCAL_RESULT','local.json')).write_text(payload)
