"""Hardware-only adapter. The v1.9 scientific modules remain byte-identical."""
from pathlib import Path
import json, os, subprocess, time, urllib.request
PILOT = Path.home() / 'CA_meta_analysis_mac/ocr_pilot_20261112'
MODEL = PILOT/'models/PaddleOCR-VL-1.6'
SERVER = None
LOG = None

def start_server(out):
    global SERVER, LOG
    import socket
    with socket.socket() as s:
        if s.connect_ex(('127.0.0.1', 8111)) == 0:
            raise RuntimeError('Port 8111 already occupied; refusing to reuse unowned server')
    command = [str(PILOT/'.venv-mlx/bin/python'), '-u', '-m', 'mlx_vlm.server',
        '--host', '127.0.0.1', '--port', '8111', '--model', str(MODEL),
        '--max-pixels', '786432', '--max-tokens', '4096', '--max-num-seqs', '1',
        '--vision-cache-size', '1', '--log-progress-interval', '256']
    LOG = (out/'mlx_server.log').open('a')
    SERVER = subprocess.Popen(command, stdout=LOG, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, env=os.environ.copy())
    started = time.monotonic()
    while time.monotonic()-started < 240:
        if SERVER.poll() is not None: raise RuntimeError('Owned MLX server exited')
        try:
            with urllib.request.urlopen('http://127.0.0.1:8111/health', timeout=3) as response:
                health = json.load(response)
            if health.get('loaded_model'):
                (out/'mlx_server_identity.json').write_text(json.dumps({'pid':SERVER.pid,
                    'command':command,'health':health,'ready_seconds':time.monotonic()-started}))
                return
        except Exception: pass
        time.sleep(1)
    raise TimeoutError('MLX server startup exceeded 240 seconds')

def stop_server():
    if SERVER is not None and SERVER.poll() is None:
        SERVER.terminate()
        try: SERVER.wait(timeout=15)
        except subprocess.TimeoutExpired: SERVER.kill(); SERVER.wait(timeout=10)
    if LOG is not None: LOG.close()

def resource_sample():
    import psutil
    v=psutil.virtual_memory();s=psutil.swap_memory()
    pressure=int(subprocess.check_output(['/usr/sbin/sysctl','-n','kern.memorystatus_vm_pressure_level'],text=True))
    return {'available_bytes':v.available,'swap_used_bytes':s.used,'pressure_level':pressure,
            'cpu_percent':psutil.cpu_percent(None)}
