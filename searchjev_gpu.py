r"""Optional SearchJev GPU launcher for the Windows Jevcraft release.
Run with .venv\Scripts\python.exe from the folder containing Start.bat.
test compares two fresh processes, using identical prompts and weights.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
PROJECT = Path.cwd()
CASES = HERE / 'trevor_gpu_cases.json'
WEIGHTS = PROJECT / 'model' / 'weights' / 'searchjev'
ADAPTER = PROJECT / 'SearchJev'
WHEELS = """triton-windows==3.6.0.post26 --hash=sha256:369a47ed3ca25f6d405387a058b8fbc62e6ff4592bbf87b0c5f6de372ab68931
fla-core==0.4.1 --hash=sha256:93c6afe4c80fc7bc705fa8aeea6a46d2cf2d77383f9619a41863c7114c801bab
einops==0.8.1 --hash=sha256:919387eb55330f5757c6bea9165c5ff5cfe63a642682ea788a6d472576d81737
"""

def require(ok, text):
    if not ok:
        raise SystemExit(text)

def check():
    require(sys.platform == 'win32' and sys.version_info[:2] == (3, 11) and sys.maxsize > 2**32,
            'Нужны Windows x64 и Python 3.11 из проекта.')
    require(Path(sys.executable).resolve() == (PROJECT/'.venv/Scripts/python.exe').resolve(),
            r'Запустите из корня проекта через .\.venv\Scripts\python.exe')
    for f in [CASES, PROJECT/'launch.py', PROJECT/'model/serve.py', ADAPTER/'adapter_config.json',
              ADAPTER/'adapter_model.safetensors', WEIGHTS/'model/model.safetensors']:
        require(f.is_file(), f'Нет файла {f}. Нужна сборка с уже загруженными весами SearchJev.')
    import torch, transformers
    print('Python', sys.version.split()[0], 'torch', torch.__version__, 'CUDA', torch.version.cuda,
          'transformers', transformers.__version__, flush=True)
    require(torch.cuda.is_available(), 'CUDA недоступна в .venv проекта.')
    print('GPU', torch.cuda.get_device_name(), 'free GiB', round(torch.cuda.mem_get_info()[0]/2**30, 2), flush=True)
    require(torch.__version__.split('.')[:2]==['2','10'] and transformers.__version__=='5.3.0',
            'Комплект рассчитан на torch 2.10.x и transformers 5.3.0 из репозитория.')
    require(torch.cuda.get_device_capability()[0]>=8 and torch.cuda.is_bf16_supported(),
            'Для этой сборки нужна NVIDIA с аппаратным BF16, начиная с Ampere.')
    return [torch.cuda.get_device_name(), torch.__version__, torch.version.cuda, transformers.__version__,
            *[hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__), CASES, PROJECT/'model/serve.py',
                ADAPTER/'adapter_config.json',ADAPTER/'adapter_model.safetensors')]]

def install(target):
    if target.is_dir():
        return
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        req=Path(tmp)/'wheels.txt'
        req.write_text(WHEELS,encoding='ascii')
        stage=Path(tmp)/'packages'
        subprocess.run([sys.executable,'-m','pip','install','--only-binary=:all:','--no-deps','--require-hashes',
                        '--target',str(stage),'-r',str(req)],check=True)
        stage.rename(target)

def compatibility_dir(target, version):
    """Work around CPython 3.11.0/1 inspect.getblock on two FLA decorators.
    Only a private copy is changed. Both kernels and all model inputs stay intact.
    """
    if version >= (3, 11, 2):
        return None
    rel = Path('fla/ops/simple_gla/parallel.py')
    original = (target / rel).read_bytes()
    require(hashlib.sha256(original).hexdigest() ==
            '48180e11ecbd15dafbeef8bae67a24da7cfb51e36dd939b43d9363eaca988538',
            'Неизвестный исходник FLA 0.4.1. Обход inspect отменён.')
    old = "lambda args: triton.cdiv(args['V'], args['BV'])"
    source = original.decode('utf-8')
    require(source.count(old)==2, 'Не найдены два декоратора FLA.')
    helper = "def _jev_nv(args):\n    return triton.cdiv(args['V'], args['BV'])\n\n\n"
    source = source.replace(old,'_jev_nv').replace('@triton.heuristics(',helper+'@triton.heuristics(',1)
    compile(source,str(rel),'exec')
    copy = target.parent/'fla041-inspect3110-v1'
    if not copy.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp)/'compat'
            shutil.copytree(target/'fla',stage/'fla',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            (stage/rel).write_bytes(source.encode('utf-8'))
            stage.rename(copy)
    require((copy/rel).read_bytes()==source.encode('utf-8'), 'Копия FLA для Python 3.11.0 отличается от ожидаемой.')
    print('Python inspect compatibility for FLA enabled',flush=True)
    return copy

def gpu_environment(env,target):
    # With pip --target the bundled tools are outside sysconfig's platlib.
    compiler = target/'triton/runtime/tcc/tcc.exe'
    cuda = target/'triton/backends/nvidia'
    for f in (compiler,compiler.with_name('libtcc.dll'),cuda/'bin/ptxas.exe',
              cuda/'include/cuda.h',cuda/'lib/x64/cuda.lib'):
        require(f.is_file(),f'Неполная установка triton-windows. Нет файла {f}')
    copy = compatibility_dir(target,sys.version_info[:3])
    paths = ([str(copy)] if copy else []) + [str(target)]
    if env.get('PYTHONPATH'):
        paths.append(env['PYTHONPATH'])
    return dict(env,PYTHONPATH=os.pathsep.join(paths),CC=str(compiler),
                CUDA_PATH=str(cuda),CUDA_HOME=str(cuda))

def ptx_environment(env,target):
    # Use this install's ptxas and a per-user work directory. Child processes only.
    work=target.parent/'ptx-work'
    work.mkdir(parents=True,exist_ok=True)
    env=env.copy()
    # This wheel derives a key from the binary name (including .EXE on Windows).
    for key in ('TRITON_PTXAS_PATH','TRITON_PTXAS.EXE_PATH'):
        if env.pop(key,None):
            print('Using bundled ptxas instead of inherited',key,flush=True)
    env.update(TEMP=str(work),TMP=str(work),TMPDIR=str(work))
    return env

def ptx_run(args,step,log=None):
    """Distinguish a failed CreateProcess from an error reported by ptxas."""
    print('[ptxas]',step,flush=True)
    try:
        proc=subprocess.run(args,close_fds=True,stdout=subprocess.PIPE if log is None else log,
                            stderr=subprocess.STDOUT if log is None else log,timeout=60)
    except OSError as exc:
        raise SystemExit(f'[ptxas] {step} | CreateProcess | {exc} | {args[0]}') from None
    except subprocess.TimeoutExpired:
        raise SystemExit(f'[ptxas] {step} | timeout 60s') from None
    if log is not None:
        log.flush()
        output=Path(log.name).read_bytes()
    else:
        output=proc.stdout
    text=output.decode('utf-8','replace').strip()
    require(proc.returncode==0,f'[ptxas] {step} | exit {proc.returncode} | {text[:1200]}')
    return text

def ptx_probe(binary,arch):
    """Probe the same assembler as the Triton wheel, before timing the model."""
    binary=Path(binary).resolve(strict=True)
    print('[ptxas] file',binary,flush=True)
    require(binary.is_file(),'ptxas.exe is not a file')
    version=ptx_run([str(binary),'--version'],'version')
    require('release' in version,'Unexpected ptxas --version output')
    print('[ptxas]',next(x for x in version.splitlines() if 'release' in x),flush=True)
    # Choose the minimum PTX version needed for the real SM.
    version='8.7' if arch>=100 else '7.8' if arch>=89 else '7.4' if arch>=87 else '7.1' if arch>=86 else '7.0'
    ptx=(f'.version {version}\n.target sm_{arch}\n.address_size 64\n'
         '.visible .entry jev_probe()\n{\n    ret;\n}\n')
    with tempfile.TemporaryDirectory() as d:
        print('[ptxas] temp',d,flush=True)
        for logmode in (False,True):
            label='triton-log' if logmode else 'pipe'
            src=Path(d)/(label+'.ptx')
            out=Path(str(src)+'.o')
            args=[str(binary),'-lineinfo','-v',f'--gpu-name=sm_{arch}',str(src),'-o',str(out)]
            if logmode:
                # Match make_cubin in triton-windows 3.6.0.post26, including the open handles.
                with tempfile.NamedTemporaryFile(dir=d,mode='w',suffix='.ptx',delete=False) as inp, \
                     tempfile.NamedTemporaryFile(dir=d,mode='r',suffix='.log',delete=False) as log:
                    inp.write(ptx)
                    inp.flush()
                    args[-3]=inp.name
                    ptx_run(args,label,log)
            else:
                src.write_text(ptx,encoding='ascii')
                ptx_run(args,label)
            require(out.is_file() and out.stat().st_size>0,f'[ptxas] {label} | missing cubin')
            print('[ptxas]',label,'OK',flush=True)


def preflight():
    import torch
    major,minor=torch.cuda.get_device_capability()
    binary=Path(os.environ['CUDA_PATH'])/'bin/ptxas.exe'
    ptx_probe(binary,10*major+minor)
    print('[FLA] Triton driver',flush=True)
    import triton
    from triton.runtime.build import get_cc
    from triton.windows_utils import find_cuda
    require(Path(get_cc()).resolve()==Path(os.environ['CC']).resolve(),'Triton не выбрал встроенный TinyCC.')
    cuda_bin,includes,libs=find_cuda()
    require(cuda_bin and includes and libs,'Triton не нашёл встроенные CUDA headers и cuda.lib.')
    print('CC',get_cc(),'CUDA bin',cuda_bin,flush=True)
    device=triton.runtime.driver.active.get_current_target()
    require(device.backend=='cuda','Triton не видит GPU NVIDIA.')
    from triton.backends.nvidia.compiler import get_ptxas
    selected=Path(get_ptxas(device.arch).path)
    require(selected.samefile(binary),f'Unexpected Triton ptxas path {selected}')
    print('[FLA] l2norm + Gated DeltaNet',flush=True)
    from transformers.models.qwen3_5 import modeling_qwen3_5 as qwen
    op=qwen.chunk_gated_delta_rule
    require(callable(op) and op.__module__.startswith('fla.'),'Transformers не подключил FLA.')
    # Compile a real, small Gated DeltaNet kernel before running the long benchmark.
    with torch.inference_mode():
        shape=(1,128,16,128)
        q,k,v=[torch.randn(shape,device='cuda',dtype=torch.bfloat16) for _ in range(3)]
        g=-torch.rand(shape[:-1],device='cuda')
        beta=torch.rand_like(g).bfloat16()
        y=op(q,k,v,g=g,beta=beta,use_qk_l2norm_in_kernel=True)[0]
        require(y.shape==v.shape and y.is_cuda and torch.isfinite(y).all().item(),
                'Не пройден тест ядра FLA на CUDA.')
    print('Triton + FLA CUDA OK',device,flush=True)

def checked_signature(env):
    # Release the probe's GPU context before loading the model on a small GPU.
    with tempfile.TemporaryDirectory() as tmp:
        report=Path(tmp)/'device.json'
        subprocess.run([sys.executable,str(Path(__file__).resolve()),'_probe',str(report)],env=env,check=True)
        return json.loads(report.read_text(encoding='utf-8'))


def serve_module():
    spec=importlib.util.spec_from_file_location('jev_gpu_serve',PROJECT/'model/serve.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def replay(engine, sync):
    records=[]
    for case in json.loads(CASES.read_text(encoding='utf-8')):
        prompt={k:case[k] for k in ('state','questions')}
        print('Warmup',case['kind'],case['tokens'],flush=True)
        engine.predict(prompt)
        sync()
        times=[]
        choices=[]
        for _ in range(3):
            start=time.perf_counter()
            result=engine.predict(prompt)
            sync()
            times.append(time.perf_counter()-start)
            require(result['usage']['input_tokens']==case['tokens'],'Длина входа отличается от журнала Trevor.')
            answer=result['answers']['branch_0']
            choices.append(answer['choice'])
        row=dict(line=case['line'],kind=case['kind'],tokens=case['tokens'],seconds=statistics.median(times),
                 samples=times,choices=choices,probabilities=answer['probabilities'])
        records.append(row)
        print(case['kind'],f"{row['seconds']:.3f}s",choices,flush=True)
    return records

def worker(output,fast):
    import torch
    s=serve_module()
    s.prepare(WEIGHTS,True,True)
    torch.backends.cuda.matmul.allow_tf32=True
    torch.backends.cudnn.allow_tf32=True
    torch.backends.cuda.enable_cudnn_sdp(False)
    engine=s.SearchJevEngine(WEIGHTS,'cuda',torch.bfloat16,ADAPTER)
    layers=[layer.linear_attn for layer in engine.model.model.layers if layer.layer_type=='linear_attention']
    kernels=[layer.chunk_gated_delta_rule.__module__ for layer in layers]
    n=sum(name.startswith('fla.') for name in kernels)
    print('FLA Gated DeltaNet',n,'/',len(layers),set(kernels),flush=True)
    if fast:
        require(n==len(layers)==18,'FLA не подключилась ко всем 18 слоям. Обычный запуск остаётся доступен.')
    else:
        require(n==0,'FLA уже активна в базовом Python. Для сравнения нужна исходная среда без FLA.')
    require(engine.status['adapter']['merged'] and engine.status['adapter']['alpha']==32,
            'Не подтверждён адаптер SearchJev с alpha=32.')
    rows=replay(engine,torch.cuda.synchronize)
    output.write_text(json.dumps(rows,indent=2),encoding='utf-8')

def compare(base,fast):
    require(len(base)==len(fast)>0,'Пустой или неполный тест.')
    changes=0
    print('case       tokens  normal_s  FLA_s  speedup   normal -> FLA   max_delta_p')
    for a,b in zip(base,fast):
        require((a['line'],a['tokens'])==(b['line'],b['tokens']),'Разные запросы.')
        delta=max(abs(v-b['probabilities'][k]) for k,v in a['probabilities'].items())
        changed=len(set(a['choices']+b['choices']))>1
        changes+=int(changed)
        print(f"{a['kind']:10} {a['tokens']:5}  {a['seconds']:7.3f}  {b['seconds']:6.3f}  "
              f"{a['seconds']/b['seconds']:5.2f}x    {a['choices'][-1]} -> {b['choices'][-1]}  "
              f"{delta:.4f}",'CHECK' if changed else '')
    ratio=sum(a['seconds'] for a in base)/sum(b['seconds'] for b in fast)
    print(f'Ускорение по сумме медиан {ratio:.2f}x. Изменений выбора или нестабильных случаев {changes}/{len(base)}.')
    return ratio,changes

def launch_args(mode,extra):
    forbidden=('--backend','--adapter-path','--external-model','--device','--weights')
    require(not any(x.split('=')[0] in forbidden for x in extra),
            'Устройство, модель, веса и адаптер уже заданы запускателем.')
    return [sys.executable,'launch.py',mode,'--device','cuda','--backend','searchjev','--adapter-path','SearchJev',*extra]

def main():
    mode=sys.argv[1] if len(sys.argv)>1 else 'check'
    if mode=='_worker':
        return worker(Path(sys.argv[2]),sys.argv[3]=='fla')
    if mode=='_probe':
        return Path(sys.argv[2]).write_text(json.dumps(check()),encoding='utf-8')
    if mode=='_preflight':
        try:
            return preflight()
        except PermissionError as exc:
            import traceback
            frames=traceback.extract_tb(exc.__traceback__)
            if any(frame.name=='make_cubin' for frame in frames):
                print('[FLA] make_cubin | ptxas |',exc,flush=True)
            raise
    require(mode in ('check','doctor','test','demo','start'),'Команды: check, doctor, test, demo, start')
    env=dict(os.environ,PYTHONUTF8='1',PYTHONUNBUFFERED='1')
    signature=checked_signature(env)
    if mode=='check':
        print('OK. Теперь выполните test.')
        return
    root=Path(os.environ['LOCALAPPDATA'])/'Jevcraft'/'searchjev-gpu'
    target=root/'fla041-triton36post26-py311'
    marker=root/'passed.json'
    if mode in ('test','doctor'):
        install(target)
    else:
        require(target.is_dir() and marker.is_file() and json.loads(marker.read_text(encoding='utf-8'))==signature,
                'Сначала выполните test в этой сборке.')
    fastenv=ptx_environment(gpu_environment(env,target),target)
    if mode in ('test','doctor'):
        print('Проверка CUDA и FLA. Первая компиляция может занять несколько минут.',flush=True)
        subprocess.run([sys.executable,str(Path(__file__).resolve()),'_preflight'],env=fastenv,check=True)
        if mode=='doctor':
            return
        marker.unlink(missing_ok=True)
        runs=[]
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            for tag,child_env in [('normal',env),('fla',fastenv)]:
                print('Testing',tag,flush=True)
                output=Path(tmp)/(tag+'.json')
                subprocess.run([sys.executable,str(Path(__file__).resolve()),'_worker',str(output),tag],
                               env=child_env,check=True)
                runs.append(json.loads(output.read_text(encoding='utf-8')))
        ratio,changes=compare(*runs)
        report=root/'benchmark.json'
        report.write_text(json.dumps(dict(system=signature,normal=runs[0],fla=runs[1],speedup=ratio,
                                          changed=changes),indent=2),encoding='utf-8')
        print('Отчёт',report)
        marker.write_text(json.dumps(signature),encoding='utf-8')
        if changes or ratio<=1:
            print('Проверьте результаты перед игрой. Обычный запуск через Start.bat.')
        return
    raise SystemExit(subprocess.call(launch_args(mode,sys.argv[2:]),env=fastenv))

if __name__=='__main__':
    try:
        main()
    except subprocess.CalledProcessError as e:
        if '_preflight' in e.cmd:
            raise SystemExit('Проверка CUDA остановлена. Сохраните строки [ptxas], [FLA] и последнюю ошибку.')
        raise SystemExit(f'Шаг завершился с кодом {e.returncode}. Для обычной игры используйте Start.bat.')
