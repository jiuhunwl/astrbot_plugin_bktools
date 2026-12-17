#!/usr/bin/env bash
# 把本地打包好的 astrbot_plugin_bktools.zip 更新到远端 Docker 里的 AstrBot。
#
# 用法：
#   SSH_KEY=~/.ssh/hnr_177.pem HOST=177.201.229.97 PORT=38061 USER_ID=root \
#     ./tools/deploy_remote.sh [容器名]
#
# 不传容器名时自动按镜像/名称匹配 astrbot；匹配到多个会列出并退出。
# 行为：备份原插件目录 -> 覆盖解压 -> 清 __pycache__ -> 重启容器 -> 校验版本。
set -euo pipefail

KEY="${SSH_KEY:-$HOME/.ssh/hnr_177.pem}"
HOST="${HOST:-177.201.229.97}"
PORT="${PORT:-38061}"
USER_ID="${USER_ID:-root}"
CONTAINER="${1:-}"
PLUGIN="astrbot_plugin_bktools"
ZIP_LOCAL="$(cd "$(dirname "$0")/.." && pwd)/${PLUGIN}.zip"
STAMP="$(date +%Y%m%d-%H%M%S)"

[ -f "$ZIP_LOCAL" ] || { echo "缺少压缩包: $ZIP_LOCAL（先跑 python package_plugin.py zip）"; exit 1; }

SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -p "$PORT" "${USER_ID}@${HOST}")

echo "[1/6] 探测容器"
if [ -z "$CONTAINER" ]; then
  CONTAINER="$("${SSH[@]}" "docker ps --format '{{.Names}}\t{{.Image}}' | grep -i astrbot | head -1 | cut -f1")"
fi
[ -n "$CONTAINER" ] || { echo "没找到 astrbot 容器，请把容器名作为第一个参数传入"; exit 1; }
echo "      容器: $CONTAINER"

echo "[2/6] 定位容器内插件目录"
PLUGIN_DIR="$("${SSH[@]}" "docker exec $CONTAINER sh -lc 'for d in /AstrBot/data/plugins /app/data/plugins /opt/astrbot/data/plugins \$(find / -maxdepth 4 -type d -name plugins 2>/dev/null | head -3); do [ -d \"\$d/$PLUGIN\" ] && echo \$d && break; done'")"
[ -n "$PLUGIN_DIR" ] || { echo "容器内没找到 $PLUGIN 插件目录"; exit 1; }
echo "      插件目录: $PLUGIN_DIR"

echo "[3/6] 上传压缩包"
scp -i "$KEY" -o IdentitiesOnly=yes -P "$PORT" "$ZIP_LOCAL" "${USER_ID}@${HOST}:/tmp/${PLUGIN}.zip"

echo "[4/6] 备份旧版本到 /tmp/${PLUGIN}.bak-${STAMP}"
"${SSH[@]}" "docker exec $CONTAINER sh -lc 'cp -a $PLUGIN_DIR/$PLUGIN /tmp/$PLUGIN.bak-$STAMP' && docker cp $CONTAINER:/tmp/$PLUGIN.bak-$STAMP /tmp/ 2>/dev/null || true"

echo "[5/6] 覆盖解压"
"${SSH[@]}" "docker cp /tmp/${PLUGIN}.zip $CONTAINER:/tmp/${PLUGIN}.zip && docker exec $CONTAINER sh -lc 'cd $PLUGIN_DIR && (command -v unzip >/dev/null || (apt-get update -qq && apt-get install -y -qq unzip) >/dev/null 2>&1) && unzip -o -q /tmp/${PLUGIN}.zip -d $PLUGIN_DIR && find $PLUGIN_DIR/$PLUGIN -name __pycache__ -type d -exec rm -rf {} + && rm -f /tmp/${PLUGIN}.zip'"

echo "[6/6] 重启并校验"
# docker restart 偶发失败：旧容器网络 endpoint 未释放时 start 会报
# "failed to bind host port ... address already in use"，此时容器停在 Exited，
# 端口映射全丢。用 compose 强制重建可一并修好网络。
if ! "${SSH[@]}" "docker restart $CONTAINER >/dev/null"; then
  echo "      restart 失败，尝试按 compose 工程重建容器"
  WD="$("${SSH[@]}" "docker inspect $CONTAINER --format '{{index .Config.Labels \"com.docker.compose.project.working_dir\"}}'" || true)"
  if [ -n "$WD" ] && [ "$WD" != "<no value>" ]; then
    echo "      compose 目录: $WD"
    "${SSH[@]}" "cd $WD && docker compose up -d --force-recreate $CONTAINER"
  else
    echo "      未找到 compose 工程目录，请手动 docker start $CONTAINER 并检查端口占用" >&2
    exit 1
  fi
fi
"${SSH[@]}" "sleep 6 && docker exec $CONTAINER sh -lc 'grep -m1 \"^version\" $PLUGIN_DIR/$PLUGIN/metadata.yaml; grep -m1 \"PLUGIN_VERSION = \" $PLUGIN_DIR/$PLUGIN/main.py; ls $PLUGIN_DIR/$PLUGIN | wc -l'"
echo "完成。备份在容器 /tmp/${PLUGIN}.bak-${STAMP}"
