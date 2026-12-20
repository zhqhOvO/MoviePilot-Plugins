from pathlib import Path
import importlib.util
import sys
import types

PACKAGE_DIR = Path(__file__).parents[1] / "plugins.v3" / "strmlinkguard"
# 让核心单测不依赖 MoviePilot 宿主及其 APScheduler 运行时。
package = types.ModuleType("strmlinkguard")
package.__path__ = [str(PACKAGE_DIR)]
sys.modules.setdefault("strmlinkguard", package)
core_path = PACKAGE_DIR / "core.py"
spec = importlib.util.spec_from_file_location("strmlinkguard.core", core_path)
module = importlib.util.module_from_spec(spec)
sys.modules["strmlinkguard.core"] = module
assert spec.loader is not None
spec.loader.exec_module(module)
