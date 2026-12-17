"""内测模式独立进程，避免演示模块的导入期配置影响内测路由和数据库。"""
import os
from pathlib import Path
import subprocess
import sys


def test_isolated_beta(tmp_path):
    (tmp_path / ".isolated-test").touch()
    env = dict(os.environ, PYTHONUTF8="1", APP_ENV="beta", BETA_DATA_DIR=str(tmp_path),
               MOCK_LLM="false", SEED_DEMO_DATA="false", WX_APP_ID="wx-offline",
               WX_APP_SECRET="unused-test-only", INVITE_CODE="test-only-2026",
               LLM_API_KEY="test-only", LLM_BASE_URL="https://unused.invalid/v1",
               LLM_MODEL="qwen3.7-flash", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               DAILY_CALLS_PER_USER="25", MAX_MEMBERS="30", MONTHLY_BUDGET_YUAN="10")
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider",
                             "-q", "--tb=short", "tests/beta_cases.py"],
                            cwd=Path(__file__).parents[1], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=120)
    print(result.stdout.decode(errors="replace"))
    assert result.returncode == 0
