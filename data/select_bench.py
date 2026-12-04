import yaml
import os
import shutil

# =========================
# 路径配置
# =========================
A_FILE = "/home/aaa/artifact-solving/data/experiments/runs/bvfp_sat/bitwuzla/0/output_with_sat.yml"
B_FILE = "/home/aaa/artifact-solving/data/experiments/runs/bvfp_sat/optsat/0/output_with_sat.yml"

BENCHMARK_ROOT = "/home/aaa/artifact-solving/data/benchmarks/bvfp_sat"
OUTPUT_DIR = "/home/aaa/artifact-solving/data/benchmarks/filtered_benchmarks"

TARGET_DIR = "imperial_svcomp_float-benchs_svcomp_mea8000.x86_64"


def load_results(filename):
    with open(filename, "r") as f:
        data = yaml.safe_load(f)

    return {
        item["benchmark"]: item.get("sat")
        for item in data.get("results", [])
    }


a_results = load_results(A_FILE)
b_results = load_results(B_FILE)

copied = 0
removed = 0

for benchmark, a_sat in a_results.items():

    # benchmark 路径中某一级目录是否为 TARGET_DIR
    parts = benchmark.split("/")

    # if TARGET_DIR not in parts:
    #     continue

    # 只处理 .smt2
    if not benchmark.endswith(".smt2"):
        continue

    b_sat = b_results.get(benchmark)

    # A = sat 且 B != sat，删除
    if a_sat == "sat" and b_sat != "sat":
        removed += 1
        continue

    src = os.path.join(BENCHMARK_ROOT, benchmark)
    dst = os.path.join(OUTPUT_DIR, benchmark)

    if not os.path.isfile(src):
        print(f"[MISSING] {src}")
        continue

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)

    copied += 1


print("=========================")
print(f"Copied : {copied}")
print(f"Removed: {removed}")
print(f"Output : {OUTPUT_DIR}")
print("=========================")