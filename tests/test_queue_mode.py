"""Queue mode: a long playlist fed through a fixed number of grid cells."""

import itertools
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gridplayer.models.video import Video
from gridplayer.params.static import VideoEndAction
from gridplayer.player.manager import Commands, Context
from gridplayer.player.managers.queue import QueueManager
from gridplayer.widgets.video_block import VideoBlock


def _video(n):
    return Video(uri=f"https://example.com/video_{n}.mp4")


_BLOCK_IDS = itertools.count()


class FakeBlock:
    def __init__(self, video):
        self.video_params = video
        self.is_video_initialized = False
        self.position = 0.0
        # unique like the real cells, even when they show the same file
        self.id = f"block-{next(_BLOCK_IDS)}"
        self.loaded = []
        self.stopped = False

    @property
    def video_id(self):
        return str(self.video_params.id)

    def queue_load(self, template, start_fraction=None):
        self.loaded.append(template)
        # like the real cell: new file, same cell identity
        self.video_params = template.model_copy(
            update={"id": self.video_params.id, "is_muted": self.video_params.is_muted}
        )
        self.fraction = start_fraction

    def set_queue_start_fraction(self, fraction):
        self.fraction = fraction

    def set_muted_soon(self, muted):
        self.video_params.is_muted = muted

    def mirror_shift(self, distance_ms):
        self.shifted = [*getattr(self, "shifted", []), distance_ms]

    def stop_playback(self):
        self.stopped = True

    def update_queue_buttons(self):
        self.buttons_updated = getattr(self, "buttons_updated", 0) + 1


class FakeBlocks(list):
    def by_id(self, _id):
        return next((b for b in self if b.id == _id), None)

    def blocks_for_ids(self, ids):
        return [b for i in ids for b in self if b.video_id == i]


@pytest.fixture
def queue():
    from gridplayer.settings import Settings

    for key in (
        "queue/slots",
        "queue/repeat",
        "queue/autostart",
        "queue/shuffle",
        "queue/mirror",
    ):
        Settings().reset(key)

    ctx = Context()
    ctx.commands = Commands()
    ctx.video_blocks = FakeBlocks()
    ctx.is_shuffle_on_load = False

    def add_direct(videos):
        added = [FakeBlock(v) for v in videos]
        ctx.video_blocks.extend(added)
        return added

    def remove(ids):
        for b in [b for b in ctx.video_blocks if b.video_id in ids]:
            ctx.video_blocks.remove(b)

    ctx.commands.update(
        {
            "add_videos_to_layout_direct": add_direct,
            "remove_video_blocks": remove,
            "layout_order": lambda: [b.video_id for b in ctx.video_blocks],
            "add_video_blocks": add_direct,
        }
    )

    manager = QueueManager(context=ctx, parent=None)
    ctx.commands.update(manager.commands)
    yield SimpleNamespace(manager=manager, ctx=ctx)

    for key in (
        "queue/slots",
        "queue/repeat",
        "queue/autostart",
        "queue/shuffle",
        "queue/mirror",
    ):
        Settings().reset(key)


def _on_screen(ctx):
    return [str(b.video_params.uri).rsplit("_", 1)[1] for b in ctx.video_blocks]


def _finish(q, cell_index):
    block = q.ctx.video_blocks[cell_index]
    q.manager.on_slot_finished(block.id)
    return block


def test_only_slot_count_videos_are_opened(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 101)])

    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4", "3.mp4", "4.mp4"]
    assert queue.manager.get_queue_progress() == "4 / 100"


def test_finished_cell_alone_gets_the_next_video(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 101)])

    others = [queue.ctx.video_blocks[i] for i in (0, 2, 3)]

    _finish(queue, 1)  # video 2 is done
    assert _on_screen(queue.ctx) == ["1.mp4", "5.mp4", "3.mp4", "4.mp4"]

    _finish(queue, 3)  # video 4 is done
    assert _on_screen(queue.ctx) == ["1.mp4", "5.mp4", "3.mp4", "6.mp4"]

    # cells 1 and 3 were never touched
    assert not others[0].loaded
    assert not others[1].loaded


def test_queue_wraps_around_when_repeating(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 7)])  # 6 videos

    _finish(queue, 0)  # -> 5
    _finish(queue, 1)  # -> 6
    _finish(queue, 2)  # -> wraps, 1
    assert _on_screen(queue.ctx) == ["5.mp4", "6.mp4", "1.mp4", "4.mp4"]


def test_queue_stops_at_the_end_without_repeat(queue):
    queue.manager.toggle_queue_repeat()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 6)])  # 5 videos

    _finish(queue, 0)  # -> 5
    block = _finish(queue, 1)  # nothing left
    assert block.stopped


def test_no_video_is_shown_twice_after_wrapping(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 6)])  # 5 videos

    _finish(queue, 0)  # -> 5
    # the next in line (1) is not on screen any more, fine
    _finish(queue, 1)  # -> 1
    # next in line is 2, which just left cell 1: allowed
    _finish(queue, 2)  # -> 2 would be fine, 3 is leaving itself
    screen = _on_screen(queue.ctx)
    assert len(set(screen)) == len(screen)


def test_short_playlist_cell_replays_its_own_video(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 5)])  # 4 = slots

    _finish(queue, 1)
    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4", "3.mp4", "4.mp4"]


def test_entering_queue_mode_keeps_first_cells_playing(queue):
    queue.ctx.commands.add_videos_to_layout_direct([_video(n) for n in range(1, 11)])
    first_four = list(queue.ctx.video_blocks[:4])

    queue.manager.toggle_queue_mode()

    assert list(queue.ctx.video_blocks) == first_four
    assert queue.manager.get_queue_progress() == "4 / 10"

    _finish(queue, 0)
    assert _on_screen(queue.ctx)[0] == "5.mp4"


def test_more_slots_fill_from_the_queue(queue, mocker):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 21)])

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=9,
    )
    queue.manager.ask_queue_slots()

    assert len(queue.ctx.video_blocks) == 9
    assert _on_screen(queue.ctx)[-1] == "9.mp4"


def test_fewer_slots_close_the_last_cells(queue, mocker):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 21)])

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=2,
    )
    queue.manager.ask_queue_slots()

    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4"]


def test_normal_mode_ignores_finished_cells(queue):
    queue.ctx.commands.add_videos_to_layout_direct([_video(1)])
    block = _finish(queue, 0)
    assert not block.loaded


# --- the cell's side ---


def _mock_block(mocker, is_queue_mode, end_action=VideoEndAction.LOOP_FILE):
    block = mocker.Mock()
    block._ctx = SimpleNamespace(is_queue_mode=is_queue_mode)
    block.video_params.loop_start = None
    block.video_params.loop_end = None
    block.video_params.end_action = end_action
    block.id = "cell"
    return block


def test_cell_asks_the_queue_instead_of_looping(mocker):
    block = _mock_block(mocker, is_queue_mode=True)

    VideoBlock.loop_end_action(block)

    block.queue_end_reached.emit.assert_called_once_with("cell")
    block._loop_to_start.assert_not_called()


def test_cell_loops_as_usual_outside_queue_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=False)

    VideoBlock.loop_end_action(block)

    block.queue_end_reached.emit.assert_not_called()
    block._loop_to_start.assert_called_once()


def test_ab_loop_still_wins_in_queue_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block.video_params.loop_start = 1000

    VideoBlock.loop_end_action(block)

    block.queue_end_reached.emit.assert_not_called()
    block._loop_to_start.assert_called_once()


def test_vlc_wrap_is_not_a_silent_loop_in_queue_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block.video_params.is_start_random = False

    VideoBlock._loop_wrapped(block)

    block.loop_end_action.assert_called_once()


def test_queue_load_swaps_the_file_but_keeps_the_cell(mocker):
    block = Mock()
    block._is_closing = False
    block._is_error = False
    block.is_video_initialized = True
    old = _video(1)
    old.volume = 0.3
    old.is_muted = True
    block.video_params = old
    cell_id = old.id

    VideoBlock.queue_load(block, _video(2))

    new = block.set_video.call_args.args[0]
    assert str(new.uri).endswith("video_2.mp4")
    assert new.id == cell_id
    assert new.volume == 0.3
    assert new.is_muted is True
    assert new.current_position == 0


# --- remembered between starts ---


def test_slot_count_is_remembered(queue, mocker):
    from gridplayer.settings import Settings

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=9,
    )
    queue.manager.ask_queue_slots()
    assert Settings().get("queue/slots") == 9

    # a fresh start picks the saved number up
    restarted = QueueManager(context=queue.ctx, parent=None)
    assert restarted.commands["get_queue_slots"]() == "9"


def test_repeat_is_remembered(queue):
    from gridplayer.settings import Settings

    queue.manager.toggle_queue_repeat()
    assert Settings().get("queue/repeat") is False

    restarted = QueueManager(context=queue.ctx, parent=None)
    assert restarted.commands["is_queue_repeat"]() is False


def test_starts_in_queue_mode_when_asked(queue):
    from gridplayer.settings import Settings

    assert queue.ctx.is_queue_mode is False

    queue.manager.toggle_queue_autostart()
    assert Settings().get("queue/autostart") is True
    # switching it on also turns queue mode on right away
    assert queue.ctx.is_queue_mode is True

    # next start
    queue.ctx.is_queue_mode = False
    restarted = QueueManager(context=queue.ctx, parent=None)
    queue.ctx.commands.update(restarted.commands)
    assert queue.ctx.is_queue_mode is True

    # videos opened right after the start go into the queue
    restarted.queue_add([_video(n) for n in range(1, 11)])
    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4", "3.mp4", "4.mp4"]


def test_no_autostart_by_default(queue):
    restarted = QueueManager(context=queue.ctx, parent=None)
    assert restarted.commands["is_queue_autostart"]() is False
    assert queue.ctx.is_queue_mode is False


# --- shuffle ---


def _play_round(q, count):
    """Let cell 0 finish over and over; return what it was handed."""
    order = []
    for _ in range(count):
        _finish(q, 0)
        order.append(int(_on_screen(q.ctx)[0].split(".")[0]))
    return order


def test_shuffle_plays_every_video_once_per_round(queue):
    queue.manager.toggle_queue_shuffle()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 101)])

    first_four = [int(x.split(".")[0]) for x in _on_screen(queue.ctx)]
    rest = _play_round(queue, 96)

    played = first_four + rest
    assert sorted(played) == list(range(1, 101))  # each exactly once
    assert played != list(range(1, 101))  # but not in playlist order


def test_each_round_is_shuffled_anew(queue):
    queue.manager.toggle_queue_shuffle()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 41)])

    _play_round(queue, 36)  # finish round one
    round_two = _play_round(queue, 40)
    round_three = _play_round(queue, 40)

    assert round_two != round_three


def test_shuffle_off_goes_back_to_playlist_order(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 21)])

    queue.manager.toggle_queue_shuffle()
    queue.manager.toggle_queue_shuffle()  # and off again

    assert _play_round(queue, 3) == [5, 6, 7]


def test_shuffle_is_remembered(queue):
    from gridplayer.settings import Settings

    queue.manager.toggle_queue_shuffle()
    assert Settings().get("queue/shuffle") is True

    restarted = QueueManager(context=queue.ctx, parent=None)
    assert restarted.commands["is_queue_shuffle"]() is True


def test_shuffle_off_by_default(queue):
    assert queue.manager.commands["is_queue_shuffle"]() is False
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 21)])
    assert _play_round(queue, 3) == [5, 6, 7]


# --- skip buttons ---


def test_skip_all_moves_every_cell_on(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 101)])

    queue.manager.queue_skip_all()

    assert _on_screen(queue.ctx) == ["5.mp4", "6.mp4", "7.mp4", "8.mp4"]
    assert queue.manager.get_queue_progress() == "8 / 100"


def test_skip_all_does_nothing_outside_queue_mode(queue):
    queue.ctx.commands.add_videos_to_layout_direct([_video(1), _video(2)])
    queue.manager.queue_skip_all()
    assert all(not b.loaded for b in queue.ctx.video_blocks)


def test_cells_are_told_when_queue_mode_changes(queue):
    queue.ctx.commands.add_videos_to_layout_direct([_video(1), _video(2)])
    blocks = list(queue.ctx.video_blocks)

    queue.manager.toggle_queue_mode()
    queue.manager.toggle_queue_mode()

    assert all(b.buttons_updated == 2 for b in blocks)


def test_overlay_skip_buttons_only_in_queue_mode():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()

    assert overlay.skip_button.isHidden()
    assert overlay.skip_all_button.isHidden()

    overlay.set_queue_buttons_visible(True)
    assert not overlay.skip_button.isHidden()
    assert not overlay.skip_all_button.isHidden()

    overlay.set_queue_buttons_visible(False)
    assert overlay.skip_button.isHidden()


def test_overlay_skip_buttons_send_their_clicks():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()
    received = []
    overlay.skip_clicked.connect(lambda: received.append("one"))
    overlay.skip_all_clicked.connect(lambda: received.append("all"))

    overlay.skip_button.clicked.emit()
    overlay.skip_all_button.clicked.emit()

    assert received == ["one", "all"]


def test_cell_skip_all_asks_the_queue(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.commands = mocker.Mock()

    VideoBlock.queue_skip_all(block)

    block._ctx.commands.queue_skip_all.assert_called_once()


# --- random spot buttons ---


def test_random_buttons_always_there():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()

    assert not overlay.random_button.isHidden()
    assert not overlay.random_all_button.isHidden()


def test_random_buttons_hide_when_stopped():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()

    overlay.set_is_stopped(True)
    assert overlay.random_button.isHidden()
    assert overlay.random_all_button.isHidden()

    overlay.set_is_stopped(False)
    assert not overlay.random_button.isHidden()
    assert not overlay.random_all_button.isHidden()


def test_random_buttons_send_their_clicks():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()
    received = []
    overlay.random_clicked.connect(lambda: received.append("one"))
    overlay.random_all_clicked.connect(lambda: received.append("all"))

    overlay.random_button.clicked.emit()
    overlay.random_all_button.clicked.emit()

    assert received == ["one", "all"]


def test_random_spot_does_what_the_r_key_does(mocker):
    block = mocker.Mock()
    block.is_video_initialized = True

    VideoBlock.random_spot(block)

    block.manual_seek.assert_called_once_with("seek_random")


def test_random_spot_waits_for_the_video(mocker):
    block = mocker.Mock()
    block.is_video_initialized = False

    VideoBlock.random_spot(block)

    block.manual_seek.assert_not_called()


def test_random_spot_all_does_what_shift_r_does(mocker):
    block = mocker.Mock()

    VideoBlock.random_spot_all(block)

    block._ctx.commands.all.assert_called_once_with("seek_random")


# --- mute / unmute all ---


def _toggle_mute(mocker, muted_states):
    from gridplayer.player.managers.video_blocks import VideoBlocksManager

    manager = mocker.Mock()
    manager._ctx.video_blocks = [
        SimpleNamespace(video_params=SimpleNamespace(is_muted=m)) for m in muted_states
    ]
    manager._is_mirror_mode.return_value = False
    VideoBlocksManager.cmd_all_toggle_muted(manager)
    return manager.all_set_muted.emit.call_args.args[0]


def test_mute_all_silences_everything_when_some_play(mocker):
    assert _toggle_mute(mocker, [False, False, False]) is True
    assert _toggle_mute(mocker, [True, False, True]) is True


def test_mute_all_brings_sound_back_when_all_silent(mocker):
    assert _toggle_mute(mocker, [True, True, True]) is False


def test_mute_all_button_is_there_and_sends_clicks():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()
    assert not overlay.mute_all_button.isHidden()

    received = []
    overlay.mute_all_clicked.connect(lambda: received.append("mute all"))
    overlay.mute_all_button.clicked.emit()
    assert received == ["mute all"]


def test_cell_mute_all_asks_every_video(mocker):
    block = mocker.Mock()

    VideoBlock.mute_unmute_all(block)

    block._ctx.commands.all_toggle_muted.assert_called_once()


# --- same video in every cell ---


def _fractions(queue):
    """Where each cell starts, with "spread" worked out like the real cell does."""
    from gridplayer.widgets.video_block import MIRROR_SPREAD

    return [
        queue.manager.queue_mirror_target(b.id)
        if b.fraction == MIRROR_SPREAD
        else b.fraction
        for b in queue.ctx.video_blocks
    ]


def test_mirror_shows_one_video_everywhere_staggered(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])

    assert _on_screen(queue.ctx) == ["1.mp4"] * 4
    assert _fractions(queue) == [0, 0.25, 0.5, 0.75]


def test_mirror_skip_moves_every_cell_to_the_next_video(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])

    _finish(queue, 2)  # skip pressed in any one cell
    assert _on_screen(queue.ctx) == ["2.mp4"] * 4
    assert _fractions(queue) == [0, 0.25, 0.5, 0.75]

    queue.manager.queue_skip_all()  # and the skip-all button
    assert _on_screen(queue.ctx) == ["1.mp4"] * 4  # repeat wraps around


def test_mirror_stops_everything_at_the_end_without_repeat(queue):
    queue.manager.toggle_queue_repeat()
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])

    _finish(queue, 0)  # -> 2
    _finish(queue, 0)  # nothing left
    assert all(b.stopped for b in queue.ctx.video_blocks)


def test_mirror_follows_the_slot_count(queue, mocker):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=2,
    )
    queue.manager.ask_queue_slots()

    assert _on_screen(queue.ctx) == ["1.mp4"] * 2
    assert _fractions(queue) == [0, 0.5]


def test_switching_mirror_on_takes_the_first_cells_video(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 11)])

    queue.manager.toggle_queue_mirror()
    assert _on_screen(queue.ctx) == ["1.mp4"] * 4

    _finish(queue, 0)
    assert _on_screen(queue.ctx) == ["2.mp4"] * 4


def test_mirror_with_shuffle_shows_each_video_once_per_round(queue):
    queue.manager.toggle_queue_shuffle()
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 21)])

    seen = [_on_screen(queue.ctx)[0]]
    for _ in range(19):
        _finish(queue, 0)
        assert len(set(_on_screen(queue.ctx))) == 1  # always one video
        seen.append(_on_screen(queue.ctx)[0])

    assert sorted(seen) == sorted(f"{n}.mp4" for n in range(1, 21))


def test_mirror_is_remembered(queue):
    from gridplayer.settings import Settings

    queue.manager.toggle_queue_mirror()
    assert Settings().get("queue/mirror") is True

    restarted = QueueManager(context=queue.ctx, parent=None)
    assert restarted.commands["is_queue_mirror"]() is True


def test_mirror_cell_loops_instead_of_moving_on(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.is_queue_mirror = True

    VideoBlock.loop_end_action(block)

    block._loop_to_start.assert_called_once()
    block.queue_end_reached.emit.assert_not_called()


def test_mirror_vlc_wrap_is_a_plain_loop(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.is_queue_mirror = True
    block.video_params.is_start_random = False

    VideoBlock._loop_wrapped(block)

    block.loop_end_action.assert_not_called()


# --- switch button: same video everywhere <-> normal queue ---


def test_mirror_button_only_in_queue_mode():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()
    assert overlay.mirror_button.isHidden()

    overlay.set_queue_buttons_visible(True)
    assert not overlay.mirror_button.isHidden()


def test_mirror_button_shows_the_current_state():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()

    overlay.set_is_mirror(True)
    assert overlay.mirror_button.is_off is False  # solid squares

    overlay.set_is_mirror(False)
    assert overlay.mirror_button.is_off is True  # checkerboard


def test_mirror_button_sends_its_click():
    from gridplayer.widgets.video_overlay import OverlayBlock

    overlay = OverlayBlock()
    received = []
    overlay.mirror_clicked.connect(lambda: received.append("switch"))
    overlay.mirror_button.clicked.emit()
    assert received == ["switch"]


def test_cell_switch_button_flips_the_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.commands = mocker.Mock()

    VideoBlock.toggle_queue_mirror(block)

    block._ctx.commands.toggle_queue_mirror.assert_called_once()


def test_switching_back_and_forth_in_queue_mode(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 11)])
    blocks = list(queue.ctx.video_blocks)
    before = getattr(blocks[0], "buttons_updated", 0)

    queue.manager.toggle_queue_mirror()  # -> same video everywhere
    assert _on_screen(queue.ctx) == ["1.mp4"] * 4
    assert blocks[0].buttons_updated == before + 1  # icons told

    queue.manager.toggle_queue_mirror()  # -> normal queue again
    # different videos right away, the first cell keeps its own
    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4", "3.mp4", "4.mp4"]

    _finish(queue, 3)  # one cell ends: only that cell moves on
    assert _on_screen(queue.ctx) == ["1.mp4", "2.mp4", "3.mp4", "5.mp4"]


# --- same video everywhere: seeking moves every cell by the same distance ---


def _seek_block(mocker, *, mirror=True, queue_mode=True, before=10_000, after=25_000):
    block = mocker.Mock()
    block._ctx = SimpleNamespace(
        is_queue_mode=queue_mode, is_queue_mirror=mirror, commands=mocker.Mock()
    )
    block.is_video_initialized = True
    block.is_live = False
    block.video_driver.length = 60_000
    block.position = 0.5
    block.time = before
    block.id = "cell-1"

    def jump(*_):
        block.time = after

    block.seek_percent.side_effect = jump
    block.seek_shift_ms.side_effect = jump
    block.seek_random.side_effect = jump
    return block


def test_seek_moves_the_other_cells_by_the_distance(mocker):
    block = _seek_block(mocker)

    VideoBlock.manual_seek(block, "seek_percent", 0.5)

    block._ctx.commands.queue_mirror_shift.assert_called_once_with("cell-1", 15_000)
    # the spacing must not be undone by seek sync
    block.sync_percent.emit.assert_not_called()


def test_seek_backwards_moves_them_back(mocker):
    block = _seek_block(mocker, before=30_000, after=25_000)

    VideoBlock.manual_seek(block, "seek_shift_ms", -5000)

    block._ctx.commands.queue_mirror_shift.assert_called_once_with("cell-1", -5000)


def test_random_jump_stays_in_its_cell(mocker):
    block = _seek_block(mocker)

    VideoBlock.manual_seek(block, "seek_random")

    block._ctx.commands.queue_mirror_shift.assert_not_called()


def test_normal_queue_seeks_as_before(mocker):
    block = _seek_block(mocker, mirror=False)

    VideoBlock.manual_seek(block, "seek_percent", 0.5)

    block._ctx.commands.queue_mirror_shift.assert_not_called()
    block.sync_percent.emit.assert_called_once()


def test_mirror_shift_wraps_around_the_end(mocker):
    block = mocker.Mock()
    block.is_video_initialized = True
    block.is_live = False
    block.video_driver.length = 60_000
    block.time = 55_000

    VideoBlock.mirror_shift(block, 10_000)

    block.seek.assert_called_once_with(5_000)


def test_queue_moves_every_other_cell(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])
    blocks = list(queue.ctx.video_blocks)

    queue.manager.queue_mirror_shift(blocks[1].id, 7000)

    assert getattr(blocks[1], "shifted", []) == []
    assert all(b.shifted == [7000] for b in blocks if b is not blocks[1])


def test_queue_ignores_shifts_outside_mirror_mode(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 5)])

    queue.manager.queue_mirror_shift(queue.ctx.video_blocks[0].id, 7000)

    assert all(not hasattr(b, "shifted") for b in queue.ctx.video_blocks)


# --- spacing worked out from the first cell ---


def test_spacing_follows_where_the_first_cell_is(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])
    anchor = queue.ctx.video_blocks[0]
    anchor.is_video_initialized = True
    anchor.position = 0.3

    targets = [queue.manager.queue_mirror_target(b.id) for b in queue.ctx.video_blocks]

    assert targets[0] is None  # the anchor is left alone
    assert targets[1:] == pytest.approx([0.55, 0.8, 0.05])


def test_more_cells_leave_the_first_one_playing(queue, mocker):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])
    anchor = queue.ctx.video_blocks[0]
    loads_before = len(anchor.loaded)

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=5,
    )
    queue.manager.ask_queue_slots()

    assert len(anchor.loaded) == loads_before  # not restarted
    assert _fractions(queue)[1:] == pytest.approx([0.2, 0.4, 0.6, 0.8])


def test_new_video_starts_the_first_cell_from_the_top(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])

    queue.manager.queue_skip_all()

    assert queue.ctx.video_blocks[0].fraction == 0


def test_cell_takes_its_place_from_the_queue_when_ready(mocker):
    from gridplayer.widgets.video_block import MIRROR_SPREAD

    block = mocker.Mock()
    block._queue_start_fraction = MIRROR_SPREAD
    block._ctx.commands.queue_mirror_target.return_value = 0.4

    VideoBlock._apply_queue_start_fraction(block)

    block.seek_percent.assert_called_once_with(0.4)
    assert block._queue_start_fraction is None


# --- same video in every cell: one cell plays the sound ---


def _sound(queue):
    return [
        "on" if not b.video_params.is_muted else "-" for b in queue.ctx.video_blocks
    ]


def _mirror_with_four(queue):
    queue.manager.toggle_queue_mirror()
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(1), _video(2)])


def test_first_cell_plays_the_sound(queue):
    _mirror_with_four(queue)
    assert _sound(queue) == ["on", "-", "-", "-"]


def test_turning_a_cell_up_takes_the_sound_from_the_other(queue):
    _mirror_with_four(queue)
    third = queue.ctx.video_blocks[2]

    queue.manager.queue_audio_solo(third.id)

    assert _sound(queue) == ["-", "-", "on", "-"]


def test_sound_cell_stays_through_the_next_video(queue):
    _mirror_with_four(queue)
    queue.manager.queue_audio_solo(queue.ctx.video_blocks[1].id)

    queue.manager.queue_skip_all()

    assert _sound(queue) == ["-", "on", "-", "-"]


def test_all_silent_then_sound_back_for_that_cell_only(queue):
    _mirror_with_four(queue)
    queue.manager.queue_audio_solo(queue.ctx.video_blocks[3].id)
    queue.ctx.video_blocks[3].video_params.is_muted = True  # turned down

    queue.manager.queue_audio_solo()

    assert _sound(queue) == ["-", "-", "-", "on"]


def test_fewer_cells_hand_the_sound_to_the_first(queue, mocker):
    _mirror_with_four(queue)
    queue.manager.queue_audio_solo(queue.ctx.video_blocks[3].id)

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=2,
    )
    queue.manager.ask_queue_slots()

    assert _sound(queue) == ["on", "-"]


def test_fewer_cells_keep_it_silent_if_it_was(queue, mocker):
    _mirror_with_four(queue)
    last = queue.ctx.video_blocks[3]
    queue.manager.queue_audio_solo(last.id)
    last.video_params.is_muted = True

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=2,
    )
    queue.manager.ask_queue_slots()

    assert _sound(queue) == ["-", "-"]


def test_more_cells_start_silent(queue, mocker):
    _mirror_with_four(queue)

    mocker.patch(
        "gridplayer.player.managers.queue.QCustomSpinboxInput.get_int",
        return_value=6,
    )
    queue.manager.ask_queue_slots()

    assert _sound(queue) == ["on", "-", "-", "-", "-", "-"]


def test_sound_rule_only_in_mirror_mode(queue):
    queue.manager.toggle_queue_mode()
    queue.manager.queue_add([_video(n) for n in range(1, 5)])
    before = _sound(queue)

    queue.manager.queue_audio_solo(queue.ctx.video_blocks[2].id)

    assert _sound(queue) == before


def test_cell_speaker_asks_for_the_sound_in_mirror_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.is_queue_mirror = True
    block._ctx.commands = mocker.Mock()
    block.video_params.is_muted = True

    VideoBlock.mute_unmute(block)

    block._ctx.commands.queue_audio_solo.assert_called_once_with("cell")
    block.set_muted.assert_not_called()


def test_cell_speaker_turns_its_own_sound_down(mocker):
    block = _mock_block(mocker, is_queue_mode=True)
    block._ctx.is_queue_mirror = True
    block._ctx.commands = mocker.Mock()
    block.video_params.is_muted = False

    VideoBlock.mute_unmute(block)

    block.set_muted.assert_called_once_with(True)


def test_cell_speaker_as_before_outside_mirror_mode(mocker):
    block = _mock_block(mocker, is_queue_mode=False)
    block._ctx.commands = mocker.Mock()
    block.video_params.is_muted = True

    VideoBlock.mute_unmute(block)

    block.set_muted.assert_called_once_with(False)
    block._ctx.commands.queue_audio_solo.assert_not_called()


def test_mute_all_brings_back_just_the_sound_cell_in_mirror_mode(mocker):
    from gridplayer.player.managers.video_blocks import VideoBlocksManager

    manager = mocker.Mock()
    manager._ctx.video_blocks = [
        SimpleNamespace(video_params=SimpleNamespace(is_muted=True)) for _ in range(3)
    ]
    manager._is_mirror_mode.return_value = True

    VideoBlocksManager.cmd_all_toggle_muted(manager)

    manager._ctx.commands.queue_audio_solo.assert_called_once_with()
    manager.all_set_muted.emit.assert_not_called()


def test_muted_soon_waits_for_a_loading_cell(mocker):
    block = mocker.Mock()
    block.is_video_initialized = False
    block.video_params.is_muted = False

    VideoBlock.set_muted_soon(block, True)

    assert block.video_params.is_muted is True
    block.set_muted.assert_not_called()
