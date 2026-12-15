#!/bin/bash
# AINovel 一键启动（macOS）
# 首次运行会创建 .venv、安装 PySide6 与可选检索依赖，然后启动桌面端。
set -u

cd "$(dirname "$0")" || exit 1

pause() {
  if [ -t 0 ]; then
    read -r -p "按回车键关闭窗口..." _
  fi
}

echo "== AINovel 启动器 =="

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "未找到 python3。请先安装 Python 3.10 或更高版本："
  echo "  https://www.python.org/downloads/macos/"
  open "https://www.python.org/downloads/macos/" 2>/dev/null || true
  pause
  exit 1
fi

if ! "$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "Python 版本过低：$("$PYTHON_BIN" -V 2>&1)"
  echo "需要 Python 3.10 及以上。"
  pause
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "创建虚拟环境 .venv ..."
  if ! "$PYTHON_BIN" -m venv .venv; then
    echo "虚拟环境创建失败。请确认 Python 安装完整（包含 venv 模块）。"
    pause
    exit 1
  fi
fi

# shellcheck disable=SC1091
source .venv/bin/activate || {
  echo "无法激活 .venv，请删除该目录后重试。"
  pause
  exit 1
}

python -m pip install --upgrade pip >/dev/null 2>&1 || true

echo "安装核心依赖（PySide6 + requests，实测安装后约 706 MB）..."
if ! python -m pip install -r requirements.txt; then
  echo "核心依赖安装失败，尝试国内镜像..."
  if ! python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt; then
    echo "PySide6 安装失败。请检查网络后重试："
    echo "  python -m pip install -r requirements.txt"
    pause
    exit 1
  fi
fi

if [ -f "requirements-optional.txt" ]; then
  echo "可选：语义检索需要 chromadb（下载约 200 MB，安装后额外约 500 MB，虚拟环境总计约 1.2 GB），按需安装："
  echo "  python -m pip install -r requirements-optional.txt"
  echo "不装也能写作，检索会自动降级并在界面提示原因。"
fi

echo "启动 AINovel 桌面端..."
python -m desktop
status=$?
if [ "$status" -ne 0 ]; then
  echo "桌面端退出，代码 $status。请把上面的报错发给维护者。"
  pause
fi
exit "$status"
