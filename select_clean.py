#!/usr/bin/env python3
"""Select top N clean, stable, low-latency proxies from latencyresult.txt."""

import argparse
import concurrent.futures
import logging
import os
import re
import socket
import statistics
import time
from collections import Counter
from typing import List, Optional, Tuple

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# Bypass system-level proxies for direct probing
for env_var in [
    "http_proxy",
    "HTTP_PROXY",
    "https_proxy",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
]:
    os.environ.pop(env_var, None)

# Countries/regions excluded due to mainland routing or platform restrictions
EXCLUDED_COUNTRIES = {"CN", "RU", "BY", "IR", "SY", "KP"}

# Major public clouds, high-abuse cheap VPS, and common proxy wholesalers
DIRTY_ASN_KEYWORDS = [
    "vultr", "constant company", "oracle", "amazon", "aws", "google", "microsoft",
    "digitalocean", "linode", "akamai", "alibaba", "aliyun", "aceville", "tencent",
    "6 collyer quay", "hetzner", "ovh", "contabo", "bytevirt", "akile", "evoxt",
    "aeza", "racknerd", "acck", "netcup", "cloudflare", "choopa", "colocrossing",
    "hostpapa", "multacom", "ucloud", "zenlayer", "greencloud", "bandwagon", "it7",
    "dmit", "claw", "huawei", "m247", "leaseweb", "datacamp", "cdn77", "scaleway",
    "upcloud", "kamatera", "hostinger", "ionos", "strato", "gcore", "g-core",
    "melbicom", "stark industries", "pfcloud", "serverius", "nforce", "worldstream",
    "quadranet", "psychz", "buyvm", "frantech", "serverhub", "virmach", "xtom",
    "misaka", "hytron", "bage cloud", "vmiss", "cloudie", "ho king comm ctr",
    "3nt solutions", "light node", "cnserver", "as56971", "timeweb", "vdsina",
    "friendhosting", "baykov", "nearoute", "softshell", "zouter", "stylish by al",
    "cyberjet", "ransom it", "uscloud", "cluster logic", "fiber logic", "skycore",
    "interconnect sm", "fornex", "green floid", "host4biz", "anton levin",
    "melbikomas", "cgi global",
]

# Preferred native ISPs, telecoms, academic networks, and reputable local providers
ISP_BONUS_KEYWORDS = [
    "broadband", "telecom", "telekom", "orange", "vodafone", "sonet", "sakura",
    "kagoya", "gmo internet", "ntt", "kddi", "softbank", "garr", "university",
    "institute", "istituto", "private customer", "comcast", "att ", "verizon",
    "charter", "telstra", "singtel", "starhub", "maxis", "celcom", "tm net",
    "true internet", "ais ", "chunghwa", "hinet", "kt corp", "lg uplus", "sk ",
    "swisscom", "telenor", "telia", "elisa", "dna oyj", "kpn", "ziggo", "bt ",
    "virgin media", "free sas", "sfr", "bouygues", "telefonica", "fastweb",
    "tim ", "a1 telekom", "upc", "belgacom", "proximus", "tdc ", "spark ",
    "rogers", "bell canada", "shaw", "esnet", "datasource", "webdock", "arbor",
    "infomaniak", "1984 ehf", "aruba spa", "edis", "ipax", "internet cz", "clouvider",
]

EU_CLEAN_COUNTRIES = {
    "CH", "DK", "NL", "DE", "FR", "AT", "SE", "FI", "NO", "IS", "IT", "PL",
    "CZ", "GB", "IE", "LT", "EE", "LV", "ES", "PT", "HU", "SK", "GR", "BE",
}
HOTSPOT_COUNTRIES = {"JP", "HK", "SG", "KR"}

LINE_RE = re.compile(r"^([^:]+):(\d+)#(\S+)\s+(.*?)\s+([0-9]+(?:\.[0-9]+)?)\s+ms$")
Record = Tuple[str, int, str, str, float]


def is_dirty_asn(asn: str) -> bool:
    low = asn.lower()
    return any(k in low for k in DIRTY_ASN_KEYWORDS)


def has_isp_bonus(asn: str) -> bool:
    low = asn.lower()
    return any(k in low for k in ISP_BONUS_KEYWORDS)


def load_records(path: str) -> List[Record]:
    records: List[Record] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            m = LINE_RE.match(line)
            if m:
                records.append(
                    (
                        m.group(1),
                        int(m.group(2)),
                        m.group(3),
                        m.group(4).strip(),
                        float(m.group(5)),
                    )
                )
    return records


def base_score(rec: Record) -> float:
    _, _, country, asn, lat = rec
    s = lat
    isp = has_isp_bonus(asn)
    if isp:
        s -= 45.0
    if country in HOTSPOT_COUNTRIES and not isp:
        s += 25.0
    elif country in EU_CLEAN_COUNTRIES:
        s -= 15.0
    return s


def build_candidate_pool(
    records: List[Record],
    target_pool_size: int,
    max_latency: float,
    max_per_country: int,
    max_per_asn: int,
) -> List[Record]:
    # Deduplicate by IP, strictly prefer 443
    best_by_ip = {}
    for rec in records:
        if rec[1] != 443:
            continue
        ip = rec[0]
        if ip not in best_by_ip or rec[4] < best_by_ip[ip][4]:
            best_by_ip[ip] = rec

    clean = [
        r
        for r in best_by_ip.values()
        if r[2] not in EXCLUDED_COUNTRIES
        and not is_dirty_asn(r[3])
        and r[4] <= max_latency
    ]
    clean.sort(key=base_score)

    pool: List[Record] = []
    seen_ips = set()
    asn_cnt: Counter = Counter()
    country_cnt: Counter = Counter()
    subnet_cnt: Counter = Counter()

    # Pass 1: strict diversity (per-country, per-ASN, per-/24)
    for rec in clean:
        ip, _, country, asn, _ = rec
        subnet = ".".join(ip.split(".")[:3])
        if (
            asn_cnt[asn] >= max_per_asn
            or country_cnt[country] >= max_per_country
            or subnet_cnt[subnet] >= 1
        ):
            continue
        pool.append(rec)
        seen_ips.add(ip)
        asn_cnt[asn] += 1
        country_cnt[country] += 1
        subnet_cnt[subnet] += 1
        if len(pool) >= target_pool_size:
            return pool

    # Pass 2: relax country/ASN caps if input was filtered (e.g. single region)
    for rec in clean:
        ip = rec[0]
        if ip in seen_ips:
            continue
        pool.append(rec)
        seen_ips.add(ip)
        if len(pool) >= target_pool_size:
            break

    return pool


def probe_node(
    rec: Record, rounds: int, timeout: float
) -> Tuple[Record, bool, Optional[float], Optional[float]]:
    if rounds <= 0:
        return rec, True, rec[4], 0.0

    ip, port = rec[0], rec[1]
    lats: List[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                lats.append((time.perf_counter() - t0) * 1000.0)
        except OSError:
            return rec, False, None, None
        time.sleep(0.05)

    return rec, True, max(lats), max(lats) - min(lats)


def collect_microsoft_nodes(
    records: List[Record], existing_ips: set
) -> List[Record]:
    """Collect unique Microsoft Corporation nodes (prefer 443 or lowest latency)."""
    ms_by_ip = {}
    for rec in records:
        ip, port, _, asn, lat = rec
        if asn != "Microsoft Corporation" or ip in existing_ips:
            continue
        if ip not in ms_by_ip:
            ms_by_ip[ip] = rec
        else:
            cur = ms_by_ip[ip]
            if (
                (port == 443 and cur[1] != 443 and lat <= cur[4] + 15.0)
                or (port == cur[1] and lat < cur[4])
                or (cur[1] != 443 and port != 443 and lat < cur[4])
            ):
                ms_by_ip[ip] = rec
    return sorted(ms_by_ip.values(), key=lambda r: r[4])


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Select clean, stable, low-latency proxies from latencyresult.txt"
    )
    parser.add_argument("-i", "--input", default="latencyresult.txt", help="Input latency result file")
    parser.add_argument("-o", "--output", default="ipinfo.txt", help="Output selected proxy file")
    parser.add_argument("-n", "--count", type=int, default=50, help="Number of proxies to select (default: 50)")
    parser.add_argument("--rounds", type=int, default=5, help="Live verification rounds (default: 5, 0 to skip)")
    parser.add_argument("--timeout", type=float, default=2.0, help="Probe timeout in seconds (default: 2.0)")
    parser.add_argument("--threads", type=int, default=40, help="Concurrent verification threads (default: 40)")
    parser.add_argument("--max-latency", type=float, default=260.0, help="Initial max latency filter in ms (default: 260)")
    parser.add_argument("--max-per-country", type=int, default=6, help="Max nodes per country in strict pass (default: 6)")
    parser.add_argument("--max-per-asn", type=int, default=2, help="Max nodes per ASN in strict pass (default: 2)")
    parser.add_argument(
        "--no-include-microsoft",
        action="store_true",
        help="Do not append unique Microsoft Corporation nodes",
    )
    args = parser.parse_args()

    if not os.path.exists(args.input):
        logger.error(f"Input file '{args.input}' not found.")
        return

    records = load_records(args.input)
    if not records:
        logger.warning(f"No valid latency records found in '{args.input}'.")
        return

    pool_size = max(args.count + 35, int(args.count * 1.7))
    pool = build_candidate_pool(
        records,
        target_pool_size=pool_size,
        max_latency=args.max_latency,
        max_per_country=args.max_per_country,
        max_per_asn=args.max_per_asn,
    )
    logger.info(f"Shortlisted {len(pool)} clean 443-port candidates from {len(records)} records.")

    verified = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.threads) as ex:
        futures = [ex.submit(probe_node, rec, args.rounds, args.timeout) for rec in pool]
        for fut in concurrent.futures.as_completed(futures):
            res = fut.result()
            if res[1]:
                verified.append(res)

    logger.info(f"Live verification ({args.rounds} rounds strict): {len(verified)}/{len(pool)} passed.")

    def final_rank(item) -> float:
        rec, _, max_l, jitter = item
        _, _, country, asn, _ = rec
        s = max_l + jitter * 0.5
        isp = has_isp_bonus(asn)
        if isp:
            s -= 35.0
        if country in HOTSPOT_COUNTRIES and not isp:
            s += 25.0
        elif country in EU_CLEAN_COUNTRIES:
            s -= 10.0
        return s

    verified.sort(key=final_rank)
    selected = verified[: args.count]
    selected.sort(key=lambda x: x[2])

    ms_appended: List[Record] = []
    if not args.no_include_microsoft:
        existing_ips = {x[0][0] for x in selected}
        ms_appended = collect_microsoft_nodes(records, existing_ips)

    with open(args.output, "w", encoding="utf-8") as f:
        for rec, _, max_l, _ in selected:
            ip, port, country, asn, _ = rec
            f.write(f"{ip}:{port}#{country} {asn} {max_l:.2f} ms\n")
        for rec in ms_appended:
            ip, port, country, asn, lat = rec
            f.write(f"{ip}:{port}#{country} {asn} {lat:.2f} ms\n")

    if selected or ms_appended:
        lats = [x[2] for x in selected] + [r[4] for r in ms_appended]
        countries = Counter([x[0][2] for x in selected] + [r[2] for r in ms_appended])
        logger.info(
            f"Saved {len(selected)} clean + {len(ms_appended)} Microsoft proxies "
            f"(total {len(selected) + len(ms_appended)}) to '{args.output}' "
            f"(min {min(lats):.2f} ms, median {statistics.median(lats):.2f} ms, "
            f"max {max(lats):.2f} ms, {len(countries)} countries)."
        )


if __name__ == "__main__":
    main()
