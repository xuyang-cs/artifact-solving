#!/usr/bin/env python
# Copyright (c) 2017, Daniel Liew
# This file is covered by the license in LICENSE.txt
# vim: set sw=4 ts=4 softtabstop=4 expandtab:
"""
Plot execution times only for the SAT intersection (Both) of two result files.
The title shows the geometric mean of baseline/QSF time ratios over Both.
"""
from load_smtrunner import add_smtrunner_to_module_search_path
add_smtrunner_to_module_search_path()
from smtrunner import ResultInfo, DriverUtil, ResultInfoUtil, analysis, event_analysis
import smtrunner.util
import matplotlib.pyplot as plt
import numpy as np

import argparse
import json
import logging
import math
import os
import random
import re
import sys

# set minor ticks on y-axis
from matplotlib.ticker import LogLocator

_logger = None

def strip(prefix, path):
    if prefix == "":
        return path
    if path.startswith(prefix):
        return path[len(prefix):]


TIMEOUT_TAGS = {'timeout', 'soft_timeout'}
# Two-sided normal approximation, 99.9% confidence.
Z_999 = 3.2905267314919255


def timing_bounds(ri, timeout):
    """Return (lower, mean, upper) from the same ten runs used for speedup."""
    tags = ri['event_tag']
    if not isinstance(tags, list) or len(tags) != 10:
        raise ValueError("Expected 10 event tags for {}".format(ri['benchmark']))
    # Match analysis.py: use one clock for the entire instance.
    times = ri.get('dsoes_wallclock_time')
    if times is None or any(
            t is None or not math.isfinite(t) or t < 0
            for t in times
    ):
        times = ri['wallclock_time']
    if len(times) != len(tags):
        raise ValueError("Mismatched run counts for {}".format(ri['benchmark']))
    values = []
    for tag, elapsed in zip(tags, times):
        if tag in TIMEOUT_TAGS:
            elapsed = timeout
        if elapsed is None or not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("Invalid time for {}".format(ri['benchmark']))
        values.append(elapsed)
    # A confidence bound crossing the timeout must not change the mean.
    return analysis.get_arithmetic_mean_and_confidence_intervals(values, Z_999)


def geometric_speedup(qsf_means, baseline_means):
    """Weight each paired instance equally on the log scale."""
    if not qsf_means or len(qsf_means) != len(baseline_means):
        raise ValueError("Speedup requires nonempty, paired Both times")
    # Subtract logs to avoid overflow or underflow in products of ratios.
    log_sum = math.fsum(
        math.log(y) - math.log(x)
        for x, y in zip(qsf_means, baseline_means)
    )
    return math.exp(log_sum / len(qsf_means))


def main(args):
    global _logger
    global _fail_count
    parser = argparse.ArgumentParser(description=__doc__)
    DriverUtil.parserAddLoggerArg(parser)
    parser.add_argument('first_result_info',
        type=argparse.FileType('r'))
    parser.add_argument('second_result_info',
        type=argparse.FileType('r'))
    parser.add_argument('--base', type=str, default="")
    parser.add_argument('--point-size', type=float, default=5, dest='point_size')
    parser.add_argument('--title-switch', dest="title_switch", default=False, action='store_true')
    parser.add_argument('--title-font-size', dest='title_font_size', default=14, type=int)
    parser.add_argument('--label-font-size', dest='label_font_size', default=12, type=int)
    parser.add_argument('--tick-font-size', dest='tick_font_size', default=10, type=int)
    parser.add_argument('--annotate-font-size', dest='annotate_font_size', default=20, type=int)
    parser.add_argument('--annotate-size', dest='annotate_size', default=30, type=int)
    parser.add_argument('--allow-merge-failures',
        dest='allow_merge_failures',
        default=False,
        action='store_true',
    )
    parser.add_argument('--max-exec-time',
        default=None,
        type=float,
        dest='max_exec_time',
    )
    parser.add_argument('--title',
        default="{speedup:.2f}x speedup",
        help="Title template. {speedup} is the geometric mean of per-instance speedups."
    )
    parser.add_argument("--xlabel",
        type=str,
        default=None,
    )
    parser.add_argument("--ylabel",
        type=str,
        default=None,
    )
    parser.add_argument("--axis-label-suffix",
        type=str,
        default=" execution time (s)",
        dest="axis_label_suffix",
    )
    parser.add_argument("--axis-label-colour",
        type=str,
        default="black",
        dest="axis_label_colour",
    )
    parser.add_argument("--annotate",
        default=False,
        action='store_true',
    )
    parser.add_argument("--annotate-use-legacy-values",
        default=False,
        action='store_true',
    )
    parser.add_argument("--output",
        default=None,
        type=argparse.FileType('wb'),
    )
    parser.add_argument("--error-bars",
        default=False,
        action='store_true',
    )
    parser.add_argument("--annotate-timeout-point",
        dest='annotate_timeout_point',
        default=False,
        action='store_true',
    )
    parser.add_argument("--require-time-abs-diff",
        dest="require_time_abs_diff",
        default=0.0,
        type=float
    )
    parser.add_argument('--true-type-fonts',
        default=False,
        action='store_true'
    )

    pargs = parser.parse_args(args)
    DriverUtil.handleLoggerArgs(pargs, parser)
    _logger = logging.getLogger(__name__)

    if not pargs.max_exec_time or not math.isfinite(pargs.max_exec_time) or pargs.max_exec_time < 0:
        _logger.error('--max-exec-time must be specified')
        return 1

    if pargs.true_type_fonts:
        smtrunner.util.set_true_type_font()

    index_to_raw_result_infos = []
    index_to_file_name = []
    for index, result_infos_file in enumerate([pargs.first_result_info, pargs.second_result_info]):
        try:
            _logger.info('Loading "{}"'.format(result_infos_file.name))
            result_infos = ResultInfo.loadRawResultInfos(result_infos_file)
            index_to_raw_result_infos.append(result_infos)
            index_to_file_name.append(result_infos_file.name)
        except ResultInfo.ResultInfoValidationError as e:
            _logger.error('Validation error:\n{}'.format(e))
            return 1
        _logger.info('Loading done')
    result_infos = None

    # Perform grouping by benchmark name
    key_to_results_infos, rejected_result_infos = ResultInfoUtil.group_result_infos_by(
            index_to_raw_result_infos)
    if len(rejected_result_infos) > 0:
        _logger.warning('There were rejected result infos')
        num_merge_failures = 0
        for index, l in enumerate(rejected_result_infos):
            _logger.warning('Index {} had {} rejections'.format(index, len(l)))
            num_merge_failures += len(l)
        if num_merge_failures > 0:
            if pargs.allow_merge_failures:
                _logger.warning('Merge failures being allowed')
            else:
                _logger.error('Merge failures are not allowed')
                return 1


    # Generate scatter points
    x_scatter_points = []
    x_scatter_errors = [[], []]
    y_scatter_points = []
    y_scatter_errors = [[], []]
    count_dual_timeout = 0
    count_x_lt_y_not_dt = 0
    count_x_gt_y_not_dt = 0
    count_x_eq_y_not_dt = 0

    # New counting vars
    bounds_incomparable_keys = set()
    x_gt_y_keys = set()
    x_lt_y_keys = set()
    x_eq_y_keys = set()
    x_eq_y_and_is_timeout_keys = set()
    for key, raw_result_info_list in sorted(key_to_results_infos.items(), key=lambda kv:kv[0]):
        _logger.info('Ranking on "{}" : '.format(key))
        if len(raw_result_info_list) != 2 or any(ri is None for ri in raw_result_info_list):
            if pargs.allow_merge_failures:
                _logger.warning("Skipping unpaired benchmark %s", key)
                continue
            raise ValueError("Missing result for {}".format(key))

        merged_tags = []
        for ri in raw_result_info_list:
            tags = ri['event_tag']
            if not isinstance(tags, list) or len(tags) != 10:
                raise ValueError("Expected 10 runs for {}".format(key))
            tag, _ = event_analysis.merge_aggregate_events(tags)
            merged_tags.append(tag)

        # Use Table 2's Both set for the points, win counts and speedup.
        if merged_tags != ['sat', 'sat']:
            continue

        qsf, baseline = raw_result_info_list
        x_scatter_point_bounds = timing_bounds(qsf, pargs.max_exec_time)
        y_scatter_point_bounds = timing_bounds(baseline, pargs.max_exec_time)
        x_scatter_point = x_scatter_point_bounds[1]
        y_scatter_point = y_scatter_point_bounds[1]
        if x_scatter_point <= 0 or y_scatter_point <= 0:
            raise ValueError("Geometric speedup requires positive mean times for {}".format(key))

        x_scatter_lower_error = x_scatter_point_bounds[1] - x_scatter_point_bounds[0]
        assert x_scatter_lower_error >= 0
        x_scatter_higher_error = x_scatter_point_bounds[2] - x_scatter_point_bounds[1]
        assert x_scatter_higher_error >= 0
        y_scatter_lower_error = y_scatter_point_bounds[1] - y_scatter_point_bounds[0]
        assert y_scatter_lower_error >= 0
        y_scatter_higher_error = y_scatter_point_bounds[2] - y_scatter_point_bounds[1]
        assert y_scatter_higher_error >= 0

        x_scatter_points.append(x_scatter_point)
        y_scatter_points.append(y_scatter_point)
        # Error bar points
        #x_scatter_errors.append((x_scatter_lower_error, x_scatter_higher_error))
        x_scatter_errors[0].append(x_scatter_lower_error)
        x_scatter_errors[1].append(x_scatter_higher_error)
        #y_scatter_errors.append((y_scatter_lower_error, y_scatter_higher_error))
        y_scatter_errors[0].append(y_scatter_lower_error)
        y_scatter_errors[1].append(y_scatter_higher_error)

        # LEGACY: Now do some counting
        if x_scatter_point == y_scatter_point:
            if all(tag in TIMEOUT_TAGS for ri in raw_result_info_list for tag in ri['event_tag']):
                x_eq_y_and_is_timeout_keys.add(key)
                count_dual_timeout += 1
            else:
                _logger.info('Found count_x_eq_y_not_dt: x: {}, key: {}'.format(
                    x_scatter_point,
                    key))
                count_x_eq_y_not_dt += 1
        elif x_scatter_point > y_scatter_point:
            count_x_gt_y_not_dt += 1
        else:
            assert x_scatter_point < y_scatter_point
            count_x_lt_y_not_dt += 1

        # SMARTER counting: uses error bounds
        if analysis.bounds_overlap(x_scatter_point_bounds, y_scatter_point_bounds):
            # Bounds overlap, we can't compare the execution times in a meaningful way
            bounds_incomparable_keys.add(key)
        else:
            # Compare the means
            if x_scatter_point > y_scatter_point and abs(x_scatter_point - y_scatter_point) > pargs.require_time_abs_diff:
                x_gt_y_keys.add(key)
            elif x_scatter_point < y_scatter_point and abs(x_scatter_point - y_scatter_point) > pargs.require_time_abs_diff:
                x_lt_y_keys.add(key)
            else:
                if pargs.require_time_abs_diff == 0.0:
                    assert x_scatter_point == y_scatter_point
                x_eq_y_keys.add(key)

    # Report counts
    print("# of points : {}".format(len(x_scatter_points)))
    print("LEGACY: count_dual_timeout: {}".format(count_dual_timeout))
    print("LEGACY: count_x_eq_y_not_dt: {}".format(count_x_eq_y_not_dt))
    print("LEGACY: count_x_gt_y_not_dt: {}".format(count_x_gt_y_not_dt))
    print("LEGACY: count_x_lt_y_not_dt: {}".format(count_x_lt_y_not_dt))
    print("")
    print("# x > y and no bound overlap: {}".format(len(x_gt_y_keys)))
    print("# x < y and no bound overlap: {}".format(len(x_lt_y_keys)))
    print("# x = y and no bound overlap: {}".format(len(x_eq_y_keys)))
    print("# incomparable: {}".format(len(bounds_incomparable_keys)))
    print("# of x = y and is timeout: {}".format(len(x_eq_y_and_is_timeout_keys)))

    # Include every plotted pair, even when the confidence intervals overlap.
    cnt = len(x_scatter_points)
    assert cnt == len(y_scatter_points)
    assert cnt == sum(map(len, (bounds_incomparable_keys, x_gt_y_keys, x_lt_y_keys, x_eq_y_keys)))
    speed_up = geometric_speedup(x_scatter_points, y_scatter_points)
    print("Both={} geometric_mean_speedup={:.17g}".format(cnt, speed_up))

    # Now plot
    # Recorded non-timeout wall times can exceed the nominal timeout.
    # Keep all means visible and use identical limits on both axes.
    axis_max = max(pargs.max_exec_time, max(x_scatter_points), max(y_scatter_points))
    axis_max *= 1.25  # Allow marker space on the logarithmic part of the axes.
    assert len(x_scatter_points) == len(y_scatter_points)
    fig, ax = plt.subplots(figsize=(4, 3))
    # fig, ax = plt.subplots()
    fig.patch.set_alpha(0.0) # Transparent
    if pargs.error_bars:
        ax.errorbar(
            x_scatter_points,
            y_scatter_points,
            xerr=x_scatter_errors,
            yerr=y_scatter_errors,
            fmt='o',
            picker=5,
            ms=pargs.point_size/2.0, # HACK
            ecolor='black',
            capsize=5,
            #capthick=10,
        )
    else:
        ax.scatter(x_scatter_points, y_scatter_points, picker=5, s=pargs.point_size)

    xlabel = index_to_file_name[0] if pargs.xlabel is None else pargs.xlabel
    ylabel = index_to_file_name[1] if pargs.ylabel is None else pargs.ylabel
    # xlabel += pargs.axis_label_suffix
    # ylabel += pargs.axis_label_suffix
    ax.xaxis.label.set_color(pargs.axis_label_colour)
    ax.yaxis.label.set_color(pargs.axis_label_colour)
    ax.tick_params(axis='x', colors=pargs.axis_label_colour, labelsize=pargs.tick_font_size)
    ax.tick_params(axis='y', colors=pargs.axis_label_colour, labelsize=pargs.tick_font_size)
    ax.set_xlabel(xlabel, fontsize=pargs.label_font_size)
    ax.set_ylabel(ylabel, fontsize=pargs.label_font_size)

    try:
        ax.set_xscale('symlog', linthresh=0.1, linscale=1)
        ax.set_yscale('symlog', linthresh=0.1, linscale=1)
    except TypeError:  # Older Matplotlib releases use axis-specific keywords.
        ax.set_xscale('symlog', linthreshx=0.1, linscalex=1)
        ax.set_yscale('symlog', linthreshy=0.1, linscaley=1)
    ax.set_xlim(0, axis_max)
    ax.set_ylim(0, axis_max)
    for axis in (ax.xaxis, ax.yaxis):
        axis.set_minor_locator(LogLocator(base=10, subs=np.arange(2.0, 10.0)))
    ax.tick_params(axis='both', which='minor', length=2, labelsize=pargs.tick_font_size)
    ax.tick_params(axis='both', which='major', length=3, labelsize=pargs.tick_font_size)

    # Construct title keyword args
    if pargs.title_switch:
        title_kwargs = {
            'num_points': len(x_scatter_points),
            'num_both': cnt,
            'speedup': speed_up,
            'xlabel': xlabel,
            'ylabel': ylabel,
            'num_keys': len(key_to_results_infos.keys()),
            'timeout': int(pargs.max_exec_time)
        }
        ax.set_title(pargs.title.format(**title_kwargs), fontsize=pargs.title_font_size)

    # Identity line
    ax.plot([0, axis_max], [0, axis_max], linewidth=1.0, color='black')

    if pargs.annotate:
        if pargs.annotate_use_legacy_values:
            _logger.warning('Displaying legacy values')
            x_lt_value_to_display = count_x_lt_y_not_dt
            x_gt_value_to_display = count_x_gt_y_not_dt
        else:
            _logger.info('Displaying new values')
            x_lt_value_to_display = len(x_lt_y_keys)
            x_gt_value_to_display = len(x_gt_y_keys)

        # Keep counts on the correct side of the diagonal, away from markers.
        points = np.column_stack((x_scatter_points, y_scatter_points))
        xy = ax.transAxes.inverted().transform(ax.transData.transform(points))

        def label_position(count, upper):
            w = (0.33 * len(str(count)) * pargs.annotate_size + 4) / (ax.bbox.width * 72 / fig.dpi)
            h = (0.48 * pargs.annotate_size + 4) / (ax.bbox.height * 72 / fig.dpi)
            candidates = []
            for u in np.arange(0.25, 0.56, 0.05):
                for v in np.arange(0.55, 0.86, 0.05):
                    if v - u < w + h:
                        continue
                    x, y = (u, v) if upper else (v, u)
                    hits = np.count_nonzero((abs(xy[:, 0]-x) < w) & (abs(xy[:, 1]-y) < h))
                    candidates.append((hits, (u-0.4)**2 + (v-0.65)**2, x, y))
            return min(candidates)[2:] if candidates else ((0.35, 0.65) if upper else (0.65, 0.35))

        ax.annotate(
            '{}'.format(x_lt_value_to_display),
            xy=label_position(x_lt_value_to_display, True),
            xycoords='axes fraction',  # 使用相对坐标 (axes fraction)
            ha='center', va='center',
            fontsize=pargs.annotate_size, color='black'
        )

        # 添加右下中间的注释
        ax.annotate(
            '{}'.format(x_gt_value_to_display),
            xy=label_position(x_gt_value_to_display, False),
            xycoords='axes fraction',  # 使用相对坐标 (axes fraction)
            ha='center', va='center',
            fontsize=pargs.annotate_size, color='black'
        )

        # if pargs.max_exec_time == 60:
        #     ax.annotate(
        #         '{}'.format(x_lt_value_to_display),
        #         xy=(20, 40),  # modified yangxu
        #         # xy=(200,400), # modified yangxu
        #         fontsize=40
        #     )
        #     ax.annotate(
        #         '{}'.format(x_gt_value_to_display),
        #         xy=(40, 20),  # modified yangxu
        #         # xy=(400,200), # modified yangxu
        #         fontsize=40
        #     )
        # elif pargs.max_exec_time == 600:
        #     ax.annotate(
        #         '{}'.format(x_lt_value_to_display),
        #         # xy=(20, 40),  # modified yangxu
        #         xy=(200, 400), # modified yangxu
        #         fontsize=40
        #     )
        #     ax.annotate(
        #         '{}'.format(x_gt_value_to_display),
        #         # xy=(40, 20),  # modified yangxu
        #         xy=(400, 200), # modified yangxu
        #         fontsize=40
        #     )

    # timeout point annotation
    if pargs.annotate_timeout_point:
        num_dual_timeouts = len(x_eq_y_and_is_timeout_keys)
        dual_timeout_txt = None
        # dual_timeout_txt = '{} dual timeout'.format(num_dual_timeouts)
        if num_dual_timeouts == 1:
            dual_timeout_txt = '{} dual timeout'.format(num_dual_timeouts)
        else:
            dual_timeout_txt = '{} dual timeout'.format(num_dual_timeouts)

        ax.annotate(dual_timeout_txt,
            # HACK -5 is to offset arrow properly
            xy=(pargs.max_exec_time - 1.00, pargs.max_exec_time), xycoords='data',
            xytext=(-50, 0), textcoords='offset points',
            arrowprops=dict(facecolor='black', shrink=0.05, width=1.5, headwidth=7.0),
            horizontalalignment='right', verticalalignment='center',
            bbox=dict(boxstyle='round',fc='None'),
            fontsize=pargs.annotate_font_size)

    # Finally show
    if pargs.output is None:
        plt.show()
    else:
        # For command line usage
        fig.savefig(pargs.output, format='pdf', bbox_inches='tight', pad_inches=0.05, dpi=30)
        plt.close(fig)
    return 0

if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
