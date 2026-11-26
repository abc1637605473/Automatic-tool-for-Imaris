import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine import local_env
from engine.native_paths import native, converter_temp
cfg = local_env.load_config(persist=False)
if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
    raise RuntimeError('未找到有效的 Imaris 10.1 安装目录，请先在页面配置 Imaris 路径')
args = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))['arguments']
for option in ('-i', '-o'):
    i = args.index(option)
    args[i + 1] = native(args[i + 1])
env = os.environ.copy()
if env.get('MOAB2_RUN_OUTPUT'):
    temp = converter_temp(cfg)
    env.update(TEMP=temp, TMP=temp)
sys.exit(subprocess.run([str(Path(cfg['imaris_install']) / 'ImarisConvert.exe')] + args, cwd=str(ROOT), env=env).returncode)
