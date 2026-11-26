#!/usr/bin/env python3
"""Summarize the benchmark CSVs and draw the report's vector figures."""

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
from pathlib import Path
import statistics

import matplotlib as mpl

mpl.use("Agg")
from matplotlib import font_manager, pyplot as plt, ticker


COLORS = ("#64748b", "#008582", "#2764b0", "#b05d16", "#9b3e70")
MARKERS = ("o", "s", "^", "D", "P")
PLACEMENTS = (("ubuntu", "Ubuntu"), ("mac", "Mac"), ("mixed", "Ubuntu + Mac"))


@dataclass(frozen=True)
class Stats:
    samples: int
    median: float
    p25: float
    p75: float
    compute: float | None


def load_stats(path, is_sort=False):
    elapsed = defaultdict(list)
    compute = defaultdict(list)
    with path.open(newline="") as source:
        for row in csv.DictReader(source):
            size = int(row["size"])
            if is_sort:
                key = ("sort", size, int(row["threads"]))
                elapsed[key].append(float(row["elapsed_ms"]))
            else:
                key = (row["placement"], size, int(row["workers"]))
                elapsed[key].append(float(row["end_to_end_ms"]))
                compute[key].append(float(row["max_compute_ms"]))
    result = {}
    for key, samples in elapsed.items():
        median = statistics.median(samples)
        if len(samples) > 1:
            p25, _, p75 = statistics.quantiles(samples, n=4, method="inclusive")
        else:
            p25 = p75 = median
        kernel = None if is_sort else statistics.median(compute[key])
        result[key] = Stats(len(samples), median, p25, p75, kernel)
    return result


def speedup(stats, key):
    placement, size, _ = key
    baseline = placement if placement in {"sort", "docker"} else "ubuntu"
    return stats[baseline, size, 1].median / stats[key].median


def write_summary(path, *datasets):
    with path.open("w", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow([
            "placement", "size", "parallelism", "samples", "median_ms", "p25_ms",
            "p75_ms", "speedup", "max_compute_median_ms",
        ])
        for stats in datasets:
            for key, row in sorted(stats.items(), key=lambda item: (item[0][1], item[0][2], item[0][0])):
                writer.writerow([
                    *key, row.samples, f"{row.median:.6f}", f"{row.p25:.6f}", f"{row.p75:.6f}",
                    f"{speedup(stats, key):.6f}", "" if row.compute is None else f"{row.compute:.6f}",
                ])


def configure_style(font_path):
    if font_path:
        font_manager.fontManager.addfont(font_path)
        cjk = font_manager.FontProperties(fname=font_path).get_name()
    else:
        installed = {font.name for font in font_manager.fontManager.ttflist}
        cjk = next((family for family in (
            "Noto Sans CJK SC", "Microsoft YaHei", "PingFang SC",
            "WenQuanYi Zen Hei", "Droid Sans Fallback",
        ) if family in installed), None)
        if cjk is None:
            raise SystemExit("Pass --cjk-font with a font that contains Simplified Chinese glyphs.")
    mpl.rcParams.update({
        "font.family": ["DejaVu Sans", cjk],
        "font.size": 10,
        "pdf.fonttype": 42,
        "axes.labelcolor": "#334155",
        "axes.edgecolor": "#cbd5e1",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.titlecolor": "#172733",
        "axes.titlesize": 12,
        "axes.titleweight": "semibold",
        "axes.axisbelow": True,
        "axes.unicode_minus": False,
        "text.color": "#243746",
        "xtick.color": "#405463",
        "ytick.color": "#405463",
        "grid.color": "#e0e8ed",
        "grid.linewidth": 0.7,
        "legend.frameon": False,
        "legend.handletextpad": 0.55,
        "legend.columnspacing": 1.3,
    })


def canvas():
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.68))
    fig.subplots_adjust(left=0.105, right=0.975, top=0.765, bottom=0.21, wspace=0.38)
    for axis in axes:
        axis.grid(axis="y")
        axis.tick_params(length=3, width=0.65)
    return fig, axes


def line_pair(axes, x, rows, speeds, series, label):
    color, marker = COLORS[series], MARKERS[series]
    style = {"color": color, "marker": marker, "linewidth": 1.6, "markersize": 4.8,
             "markeredgecolor": "white", "markeredgewidth": 0.45}
    values = [row.median for row in rows]
    axes[0].errorbar(
        x, values, yerr=[[row.median - row.p25 for row in rows],
                         [row.p75 - row.median for row in rows]],
        elinewidth=0.9, capsize=2, alpha=0.9, **style,
    )
    return axes[1].plot(x, speeds, label=label, **style)[0]


def curve_axes(axes, x, x_labels, dimension):
    timing, speeding = axes
    timing.set_title("运行时间", loc="left")
    timing.set_ylabel("耗时（毫秒）")
    timing.set_yscale("log")
    timing.yaxis.set_major_formatter(ticker.FuncFormatter(lambda n, _: f"{n:g}"))
    speeding.set_title("加速比", loc="left")
    speeding.set_ylabel("倍")
    speeding.set_ylim(bottom=0)
    for axis in axes:
        axis.set_xlabel(dimension)
        axis.set_xticks(x, x_labels)
        axis.set_xlim(x[0] - 0.15, x[-1] + 0.15)


def save(fig, path):
    fig.savefig(path, metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)


def scaling(stats, placement, out):
    sizes = sorted({key[1] for key in stats})
    counts = sorted({key[2] for key in stats})
    x = list(range(len(counts)))
    fig, axes = canvas()
    handles = []
    labels = {1_000: "1 K", 10_000: "10 K", 100_000: "100 K",
              1_000_000: "1 M", 10_000_000: "10 M"}
    for series, size in enumerate(sizes):
        keys = [(placement, size, count) for count in counts]
        label = labels.get(size, str(size))
        handles.append(line_pair(axes, x, [stats[key] for key in keys],
                                 [speedup(stats, key) for key in keys], series, label))
    axes[1].axhline(1, color="#a0acb5", linewidth=0.85, linestyle=":", zorder=0)
    ideal = axes[1].plot(x, counts, color="#7b8790", linewidth=1, linestyle="--",
                        label="理想加速", zorder=1)[0]
    dimension = "线程数" if placement == "sort" else "工作进程数"
    curve_axes(axes, x, [str(count) for count in counts], dimension)
    axes[1].yaxis.set_major_locator(ticker.MaxNLocator(integer=True, nbins=5))
    fig.legend(handles=[*handles, ideal], ncol=len(handles) + 1,
               loc="upper center", bbox_to_anchor=(0.53, 0.995), fontsize=9.5)
    save(fig, out)


def lan_scaling(stats, out):
    sizes = sorted({key[1] for key in stats})
    x = list(range(len(sizes)))
    fig, axes = canvas()
    handles = []
    for series, (placement, label) in enumerate(PLACEMENTS):
        count = 2 if placement == "mixed" else 1
        keys = [(placement, size, count) for size in sizes]
        handles.append(line_pair(axes, x, [stats[key] for key in keys],
                                 [speedup(stats, key) for key in keys], series, label))
    curve_axes(axes, x, [str(size) for size in sizes], "矩阵边长")
    axes[1].yaxis.set_major_locator(ticker.MaxNLocator(nbins=5))
    fig.legend(handles=handles, ncol=len(handles), loc="upper center",
               bbox_to_anchor=(0.53, 0.995))
    save(fig, out)


def matrix_compute(docker, lan, out):
    size = max(key[1] for key in docker)
    counts = sorted({key[2] for key in docker})
    groups = [
        ("Docker 容器", [str(count) for count in counts],
         [docker["docker", size, count] for count in counts]),
        ("物理机实测", [label for _, label in PLACEMENTS],
         [lan[placement, size, 2 if placement == "mixed" else 1]
          for placement, _ in PLACEMENTS]),
    ]
    fig, axes = canvas()
    limit = max(row.median for _, _, rows in groups for row in rows) * 1.2
    for axis, (title, labels, rows) in zip(axes, groups):
        x = range(len(rows))
        end = axis.bar([i - 0.19 for i in x], [row.median for row in rows], width=0.34,
                       color="#2764b0", label="端到端")
        compute = axis.bar([i + 0.19 for i in x], [row.compute for row in rows], width=0.34,
                           color="#b05d16", label="最慢工作进程的计算")
        axis.bar_label(end, fmt="%.0f", padding=2, fontsize=9, color="#334155")
        axis.bar_label(compute, fmt="%.0f", padding=-12, fontsize=9, color="white")
        axis.set_title(title, loc="left")
        axis.set_xticks(x, labels)
        axis.set_ylim(0, limit)
        axis.set_ylabel("耗时（毫秒）")
        axis.yaxis.set_major_locator(ticker.MaxNLocator(nbins=4))
    axes[0].set_xlabel("工作进程数")
    axes[1].set_xlabel("工作进程所在机器")
    fig.legend(*axes[0].get_legend_handles_labels(), ncol=2,
               loc="upper center", bbox_to_anchor=(0.53, 0.995))
    save(fig, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("docs/results"))
    parser.add_argument("--figures", type=Path, default=Path("docs/figures"))
    parser.add_argument("--cjk-font", type=Path)
    args = parser.parse_args()
    configure_style(args.cjk_font)
    sort = load_stats(args.results / "sort.csv", is_sort=True)
    docker = load_stats(args.results / "docker.csv")
    lan = load_stats(args.results / "lan.csv")
    args.figures.mkdir(parents=True, exist_ok=True)
    write_summary(args.results / "summary.csv", sort, docker, lan)
    scaling(sort, "sort", args.figures / "sort-scaling.pdf")
    scaling(docker, "docker", args.figures / "docker-scaling.pdf")
    lan_scaling(lan, args.figures / "lan-scaling.pdf")
    matrix_compute(docker, lan, args.figures / "matrix-compute.pdf")


if __name__ == "__main__":
    main()
