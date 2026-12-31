#!/bin/bash

# 设置遇到错误立即退出
set -e

# 获取脚本所在目录，确保在正确的路径执行
cd "$(dirname "$0")"

echo "--- 正在删除旧的 proxyList.txt ---"
rm -f proxyList.txt

echo "--- 正在从 GitHub 下载最新的 proxyList.txt ---"
# if wget -O proxyList.txt https://raw.githubusercontent.com/NiREvil/vless/refs/heads/main/edge/assets/REvil-proxies.csv; then
if wget -O proxyList.txt https://raw.githubusercontent.com/FoolVPN-ID/Nautica/refs/heads/main/proxyList.txt ; then
    echo "下载成功。"
else
    echo "下载失败，请检查网络连接。"
    exit 1
fi

# 获取地区参数（可选）
REGION=$1
REGION_ARG=""
if [ -n "$REGION" ]; then
    REGION_ARG="-r $REGION"
    echo "--- 正在运行延迟测试 (仅限地区: $REGION) ---"
else
    echo "--- 正在运行延迟测试 (所有地区) ---"
fi

python3 ./latency.py -t 50 --timeout 2.0 $REGION_ARG

echo "--- 正在提取延迟最短的 50 个节点到 ipinfo.txt ---"
awk '!/ Failed$/ { print; if (++n == 50) exit }' latencyresult.txt > ipinfo.txt

echo "--- 正在提交更改到 Git ---"
git add .
# 使用当前时间作为提交信息的一部分，更具可读性
git commit -m "update: $(date '+%Y-%m-%d %H:%M:%S')" || echo "没有更改需要提交"

echo "--- 正在推送至远程仓库 ---"
git push

echo "--- 所有任务已完成！ ---"
