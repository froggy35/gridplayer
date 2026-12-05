"""The auto grid follows the shape of the window, and of the monitors."""

import pytest

from gridplayer.utils.layout.flow_layout import FlowLayout, FlowMode


def _flow(count, aspect=None, multiple=1, mode=FlowMode.ROWS, size=0):
    flow = FlowLayout(mode=mode, size=size, ids=[str(i) for i in range(count)])
    flow.area_aspect = aspect
    flow.col_multiple = multiple
    return flow


@pytest.mark.parametrize("count", range(1, 26))
@pytest.mark.parametrize("mode", [FlowMode.ROWS, FlowMode.COLS])
def test_ordinary_window_looks_as_it_always_did(count, mode):
    classic = _flow(count, mode=mode).displayed_size()
    assert _flow(count, 16 / 9, mode=mode).displayed_size() == classic


@pytest.mark.parametrize(
    ("count", "expected"),
    [(2, (2, 1)), (4, (2, 2)), (6, (4, 2)), (8, (4, 2)), (12, (4, 3))],
)
def test_two_monitors(count, expected):
    assert _flow(count, 32 / 9, multiple=2).displayed_size() == expected


@pytest.mark.parametrize("count", range(2, 26))
def test_no_video_across_the_monitor_edge(count):
    cols, rows = _flow(count, 32 / 9, multiple=2).displayed_size()
    assert cols % 2 == 0
    assert cols * rows >= count


def test_wide_window_without_the_edge_rule_uses_the_room():
    assert _flow(3, 32 / 9).displayed_size() == (3, 1)


def test_tall_window_stacks_videos():
    cols, rows = _flow(4, 9 / 16).displayed_size()
    assert rows > cols


def test_chosen_grid_size_is_left_alone():
    assert _flow(9, 32 / 9, multiple=2, size=3).displayed_size() == (3, 3)


def test_no_stretched_last_row_across_the_edge():
    flow = _flow(5, 32 / 9, multiple=2)
    flow.is_fit = True
    assert flow.is_fit_effective is False

    flow.col_multiple = 1
    assert flow.is_fit_effective is True


def test_positions_follow_the_fitted_grid():
    flow = _flow(8, 32 / 9, multiple=2)  # 4x2
    assert flow.position_of("4") == (1, 0)
    assert flow.id_at(0, 3) == "3"
