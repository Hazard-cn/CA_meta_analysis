ENVIRONMENT_READY = False
assert globals().get('CONFIGURATION_READY', False) and globals().get('BUNDLE_READY', False), '请先完成第1、2步。'
assert gpu_identity() == GPU, 'GPU发生变化，请重新从第1步开始。'
BOOT = Path('/content/paddleocr_vl_bootstrap')
VENV = Path('/content/paddleocr_vl_py312_cu126_v140')
PYTHON = VENV / 'bin' / 'python'
INSTALL_LOG = WORK / ('install_' + SESSION_ID + '.log')
REQUIRED = {'paddleocr': '3.7.0', 'paddlex': '3.7.2', 'paddlepaddle-gpu': '3.3.0',
            'sentencepiece': '0.2.1', 'protobuf': '6.33.4', 'pymupdf': '2.1'}
SUPPORT_PACKAGES = ['openpyxl', 'beautifulsoup4', 'latex2mathml', 'psutil', 'nvidia-ml-py', 'Pillow', 'PyYAML']
uv_env = os.environ.copy()
uv_env.update(PYTHONPATH=str(BOOT), UV_CACHE_DIR='/content/paddleocr_vl_cache/uv')
pip_env = os.environ.copy()
pip_env.update(PIP_CACHE_DIR='/content/paddleocr_vl_cache/pip', PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_PROGRESS_BAR='off')

def run_logged(command, env=None):
    started = time.perf_counter()
    with INSTALL_LOG.open('a', encoding='utf-8') as log:
        log.write('\nCOMMAND ' + repr(command) + '\n')
        log.flush()
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            while True:
                try:
                    code = proc.wait(timeout=30)
                    break
                except subprocess.TimeoutExpired:
                    print('环境准备仍在进行，当前命令已耗时', round(time.perf_counter() - started), '秒', flush=True)
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            raise
        if code:
            print('\n'.join(INSTALL_LOG.read_text(encoding='utf-8', errors='replace').splitlines()[-35:]))
            raise subprocess.CalledProcessError(code, command)

install_started = time.perf_counter()
try:
    with timed_stage('installation_and_gpu_check'):
        if not (BOOT / 'uv').exists():
            run_logged([sys.executable, '-m', 'pip', 'install', '-q', '--target', str(BOOT), 'uv'])
        if not PYTHON.exists():
            run_logged([sys.executable, '-m', 'uv', 'venv', '--python', '3.12', '--seed', str(VENV)], env=uv_env)
        version_check = "import importlib.metadata as m,sys; assert sys.version_info[:2]==(3,12); required=" + repr(REQUIRED) + "; assert all(m.version(k)==v for k,v in required.items()); [m.version(k) for k in " + repr(SUPPORT_PACKAGES) + "]"
        versions_ok = subprocess.run([str(PYTHON), '-c', version_check], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if versions_ok:
            print('同一虚拟机中固定版本已安装，复用环境。')
        else:
            print('安装固定版本，详情写入日志。')
            run_logged([str(PYTHON), '-m', 'pip', 'install', 'paddlepaddle-gpu==3.3.0', '-i', 'https://www.paddlepaddle.org.cn/packages/stable/cu126/'], env=pip_env)
            run_logged([str(PYTHON), '-m', 'pip', 'install', 'paddleocr[doc-parser]==3.7.0',
                        'paddlex==3.7.2', 'sentencepiece==0.2.1', 'protobuf==6.33.4', 'pymupdf==2.1', *SUPPORT_PACKAGES], env=pip_env)
        run_logged([str(PYTHON), '-c', version_check])
        run_logged([str(PYTHON), '-m', 'pip', 'check'])
        GPU_PREFLIGHT = __GPU_PREFLIGHT__
        ENVIRONMENT_FILE = WORK / 'environment_check.json'
        run_logged([str(PYTHON), '-c', GPU_PREFLIGHT, '12.6', str(ENVIRONMENT_FILE)])
        ENVIRONMENT_REPORT = json.loads(ENVIRONMENT_FILE.read_text(encoding='utf-8'))
        assert re.search(r'\bL4\b', ENVIRONMENT_REPORT['device_name']), 'Paddle没有使用L4。'
        aio.atomic_json(OUTPUT_ROOT / 'measurements' / (SESSION_ID + '_environment.json'), ENVIRONMENT_REPORT)
        ENVIRONMENT_READY = True
finally:
    INSTALL_SECONDS = time.perf_counter() - install_started
    if INSTALL_LOG.is_file():
        shutil.copyfile(INSTALL_LOG, OUTPUT_ROOT / 'measurements' / INSTALL_LOG.name)
print('安装与GPU自检通过，耗时', round(INSTALL_SECONDS, 2), '秒。模型推理将在下一步单独验证。')
