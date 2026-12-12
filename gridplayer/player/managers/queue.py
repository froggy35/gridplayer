"""Queue mode: a long playlist fed through a limited number of grid slots.

The playlist is one shared queue. Only ``slots`` videos play at the same
time; whenever one of them finishes, only that cell is handed the next
video from the queue, while every other cell keeps playing untouched.

    Playlist -> queue -> free grid slots

With repeat on, the queue wraps around to the first video after the last
one and playback goes on forever.
"""

import random

from gridplayer.dialogs.input_dialog import QCustomSpinboxInput
from gridplayer.models.video import Video
from gridplayer.params.static import VideoInitialState
from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils.qt import translate
from gridplayer.widgets.video_block import MIRROR_SPREAD

MAX_SLOTS = 64


class QueueManager(ManagerBase):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._ctx.is_queue_mode = Settings().get("queue/autostart")
        # one video at a time, shown in every cell, staggered in time
        self._ctx.is_queue_mirror = Settings().get("queue/mirror")
        self._mirror_current: Video | None = None
        # same video in every cell: the one cell that plays the sound
        self._audio_cell_id: str | None = None

        # remembered between starts (per copy, in the portable version)
        self._slots = min(max(Settings().get("queue/slots"), 1), MAX_SLOTS)
        self._is_repeat = Settings().get("queue/repeat")
        self._is_shuffle = Settings().get("queue/shuffle")

        # templates of every video, in the order they were added
        self._playlist: list[Video] = []
        # the same videos in the order this round plays them
        # (playlist order, or shuffled)
        self._queue: list[Video] = []
        # index of the next template to hand out
        self._cursor = 0

    @property
    def commands(self):
        return {
            "toggle_queue_mode": self.toggle_queue_mode,
            "is_queue_mode": lambda: self._ctx.is_queue_mode,
            "ask_queue_slots": self.ask_queue_slots,
            "get_queue_slots": lambda: str(self._slots),
            "toggle_queue_repeat": self.toggle_queue_repeat,
            "is_queue_repeat": lambda: self._is_repeat,
            "toggle_queue_mirror": self.toggle_queue_mirror,
            "is_queue_mirror": lambda: self._ctx.is_queue_mirror,
            "toggle_queue_shuffle": self.toggle_queue_shuffle,
            "is_queue_shuffle": lambda: self._is_shuffle,
            "toggle_queue_autostart": self.toggle_queue_autostart,
            "is_queue_autostart": lambda: Settings().get("queue/autostart"),
            "get_queue_progress": self.get_queue_progress,
            "queue_add": self.queue_add,
            "queue_skip_all": self.queue_skip_all,
            "queue_mirror_shift": self.queue_mirror_shift,
            "queue_mirror_target": self.queue_mirror_target,
            "queue_audio_solo": self.queue_audio_solo,
        }

    # --- mode ---

    def toggle_queue_mode(self):
        if self._ctx.is_queue_mode:
            self._leave_queue_mode()
        else:
            self._enter_queue_mode()

    def _enter_queue_mode(self):
        """Turn what is on screen into the queue without restarting anything.

        The first ``slots`` videos in grid order stay exactly as they are and
        keep playing; the rest are closed and wait in the queue.
        """

        self._ctx.is_queue_mode = True
        self._update_queue_buttons()

        blocks = self._blocks_in_grid_order()

        self._playlist = [_template_from(vb.video_params) for vb in blocks]
        self._queue = list(self._playlist)
        self._cursor = min(self._slots, len(self._queue))

        if self._ctx.is_queue_mirror:
            # the first video goes to every cell, the rest waits
            self._cursor = min(1, len(self._queue))
            self._mirror_current = self._queue[0] if self._queue else None

        # what is on screen stays, the rest waits in random order
        if self._is_shuffle:
            self._shuffle_unplayed()

        if self._mirror_current is not None:
            self._mirror_show(keep_anchor=True)
            return

        extra = blocks[self._slots :]
        if extra:
            self._ctx.commands.remove_video_blocks([vb.video_id for vb in extra])

        self._log.debug(
            f"Queue mode on: {len(self._queue)} videos, {self._slots} slots"
        )

    def _leave_queue_mode(self):
        """Keep whatever is playing, forget the queue."""

        self._ctx.is_queue_mode = False
        self._update_queue_buttons()
        self._mirror_current = None
        self._audio_cell_id = None
        self._playlist = []
        self._queue = []
        self._cursor = 0

        self._log.debug("Queue mode off")

    # --- settings ---

    def ask_queue_slots(self):
        slots = QCustomSpinboxInput.get_int(
            parent=self.parent(),
            title=translate("Queue", "Videos playing at the same time"),
            initial_value=self._slots,
            _min=1,
            _max=MAX_SLOTS,
        )

        if slots == self._slots:
            return

        self._slots = slots
        Settings().set("queue/slots", slots)

        if self._ctx.is_queue_mode:
            self._apply_slot_count()

    def _apply_slot_count(self):
        if self._ctx.is_queue_mirror and self._mirror_current is not None:
            self._mirror_show(keep_anchor=True)
            return

        blocks = self._blocks_in_grid_order()

        if len(blocks) > self._slots:
            extra = blocks[self._slots :]
            self._ctx.commands.remove_video_blocks([vb.video_id for vb in extra])
            return

        self._fill_free_slots()

    def toggle_queue_repeat(self):
        self._is_repeat = not self._is_repeat
        Settings().set("queue/repeat", self._is_repeat)

    def toggle_queue_mirror(self):
        self._ctx.is_queue_mirror = not self._ctx.is_queue_mirror
        Settings().set("queue/mirror", self._ctx.is_queue_mirror)
        self._update_queue_buttons()

        if not self._ctx.is_queue_mode:
            return

        if not self._ctx.is_queue_mirror:
            # back to the normal queue: the first cell keeps its video,
            # the others get the next ones in line straight away
            self._mirror_current = None
            for vb in self._blocks_in_grid_order()[1:]:
                template = self._take_next(leaving=vb)
                if template is None:
                    break
                vb.queue_load(template)
            return

        blocks = self._blocks_in_grid_order()
        if not blocks:
            return

        # the first cell plays the sound, the others are silent
        self._audio_cell_id = blocks[0].id
        self._apply_audio_solo(is_sound_on=True)

        # the first cell's video goes to every cell
        first = blocks[0].video_params
        self._mirror_current = _template_from(first)
        for index, template in enumerate(self._queue):
            if template.uri == first.uri:
                self._cursor = index + 1
                break

        self._mirror_show(keep_anchor=True)

    def _mirror_advance(self):
        template = self._take_next(avoid_duplicates=False)

        if template is None:
            # queue ran out and repeat is off
            for vb in self._ctx.video_blocks:
                vb.stop_playback()
            return

        self._mirror_current = template
        self._mirror_show()

    def _mirror_show(self, keep_anchor=False):
        # if the sound cell goes away, the next one carries on as it was;
        # on a fresh start the first cell plays the sound
        was_audible = self._is_audio_cell_audible()
        self._mirror_show_cells(keep_anchor)
        self._apply_audio_solo(
            is_new_cell_audible=True if was_audible is None else was_audible
        )

    def _is_audio_cell_audible(self):
        if self._audio_cell_id is None:
            return None

        vb = self._ctx.video_blocks.by_id(self._audio_cell_id)
        if vb is None or vb.video_params is None:
            return None

        return not vb.video_params.is_muted

    def _mirror_show_cells(self, keep_anchor=False):
        """Every cell plays the current video, evenly spread across it.

        The first cell is the anchor and the others are spread out from it.
        A new video starts the anchor from the top; otherwise (more or fewer
        cells, switching the mode on) the anchor plays on undisturbed and
        only the others move.
        """

        template = self._mirror_current

        blocks = self._blocks_in_grid_order()
        if len(blocks) > self._slots:
            extra = blocks[self._slots :]
            self._ctx.commands.remove_video_blocks([vb.video_id for vb in extra])

        existing = set(self._ctx.video_blocks)
        missing = self._slots - len(self._ctx.video_blocks)
        if missing > 0:
            self._ctx.commands.add_videos_to_layout_direct(
                [_fresh_video(template) for _ in range(missing)]
            )

        for index, vb in enumerate(self._blocks_in_grid_order()):
            if index == 0:
                is_playing_it = (
                    vb.video_params is not None and vb.video_params.uri == template.uri
                )
                if keep_anchor and vb in existing and is_playing_it:
                    continue
                target = 0
            else:
                target = MIRROR_SPREAD

            if vb in existing:
                vb.queue_load(template, start_fraction=target)
            else:
                # brand new cell, already loading the right video
                vb.set_queue_start_fraction(target)

    def queue_audio_solo(self, block_id=None):
        """Give the sound to one cell and silence the rest.

        Without a cell given, the one that had the sound last gets it back
        (or the first cell, if that one is gone).
        """

        if not (self._ctx.is_queue_mode and self._ctx.is_queue_mirror):
            return

        if block_id is not None:
            self._audio_cell_id = block_id

        self._apply_audio_solo(is_sound_on=True)

    def _apply_audio_solo(self, is_sound_on=None, is_new_cell_audible=True):
        """One cell audible (or none, if it was turned down), the rest muted."""

        blocks = self._blocks_in_grid_order()
        if not blocks:
            return

        ids = [vb.id for vb in blocks]
        if self._audio_cell_id not in ids:
            # no sound cell (yet, or any more): the first cell takes over
            self._audio_cell_id = ids[0]
            if is_sound_on is None:
                is_sound_on = is_new_cell_audible

        for vb in blocks:
            if vb.id != self._audio_cell_id:
                vb.set_muted_soon(True)
                continue

            if is_sound_on is None:
                # keep whatever the cell had, unless it is new to the job
                continue
            vb.set_muted_soon(not is_sound_on)

    def queue_mirror_target(self, block_id):
        """Where in the video a cell belongs, from the anchor's position."""

        if not (self._ctx.is_queue_mode and self._ctx.is_queue_mirror):
            return None

        blocks = self._blocks_in_grid_order()
        ids = [vb.id for vb in blocks]
        if block_id not in ids:
            return None

        index = ids.index(block_id)
        if index == 0:
            return None

        anchor = blocks[0]
        cell = blocks[index]
        base = 0.0
        if (
            anchor.is_video_initialized
            and anchor.video_params is not None
            and cell.video_params is not None
            and anchor.video_params.uri == cell.video_params.uri
        ):
            base = anchor.position

        return (base + index / len(blocks)) % 1

    def toggle_queue_shuffle(self):
        self._is_shuffle = not self._is_shuffle
        Settings().set("queue/shuffle", self._is_shuffle)

        if self._is_shuffle:
            # mix up what has not been played yet in this round
            self._shuffle_unplayed()
        else:
            # back to playlist order, carrying on after the videos
            # this round has already played
            played = self._queue[: self._cursor]
            played_ids = {id(t) for t in played}
            rest = [t for t in self._playlist if id(t) not in played_ids]
            self._queue = played + rest

    def _shuffle_unplayed(self):
        unplayed = self._queue[self._cursor :]
        random.shuffle(unplayed)
        self._queue[self._cursor :] = unplayed

    def _start_new_round(self):
        self._queue = list(self._playlist)
        if self._is_shuffle:
            random.shuffle(self._queue)
        self._cursor = 0

    def toggle_queue_autostart(self):
        is_autostart = not Settings().get("queue/autostart")
        Settings().set("queue/autostart", is_autostart)

        # switching it on means "this is how I want it": go there right away
        if is_autostart and not self._ctx.is_queue_mode:
            self._enter_queue_mode()

    def get_queue_progress(self):
        if not self._queue:
            return "0 / 0"
        return f"{min(self._cursor, len(self._queue))} / {len(self._queue)}"

    # --- feeding the queue ---

    def queue_add(self, videos):
        """New videos go to the end of the queue; free slots get filled."""

        videos = [_template_from(v) for v in videos]

        if self._ctx.is_shuffle_on_load:
            random.shuffle(videos)

        self._playlist.extend(videos)
        self._queue.extend(videos)

        if self._is_shuffle:
            # new videos land at random spots among the ones still to come
            self._shuffle_unplayed()

        self._fill_free_slots()

    def on_videos_loaded(self, videos):
        """A playlist file was opened."""

        if self._ctx.is_queue_mode:
            self.queue_add(videos)
            return

        self._ctx.commands.add_video_blocks(videos)

    def on_playlist_closed(self):
        self._mirror_current = None
        self._audio_cell_id = None
        self._playlist = []
        self._queue = []
        self._cursor = 0

    def _fill_free_slots(self):
        if self._ctx.is_queue_mirror:
            if self._mirror_current is None:
                self._mirror_current = self._take_next(avoid_duplicates=False)
                if self._mirror_current is None:
                    return
                self._mirror_show()
            elif len(self._ctx.video_blocks) != self._slots:
                self._mirror_show(keep_anchor=True)
            return

        free = self._slots - len(self._ctx.video_blocks)
        if free <= 0:
            return

        to_add = []
        for _ in range(free):
            template = self._take_next(extra_on_screen=to_add)
            if template is None:
                break
            to_add.append(template)

        if to_add:
            self._ctx.commands.add_videos_to_layout_direct(
                [_fresh_video(t) for t in to_add]
            )

    # --- a slot finished ---

    def queue_mirror_shift(self, block_id, distance_ms):
        """One cell was moved: move the others by the same distance."""

        if not (self._ctx.is_queue_mode and self._ctx.is_queue_mirror):
            return

        for vb in self._ctx.video_blocks:
            if vb.id != block_id:
                vb.mirror_shift(distance_ms)

    def queue_skip_all(self):
        """Every cell moves on to its next video at once."""

        if not self._ctx.is_queue_mode:
            return

        if self._ctx.is_queue_mirror:
            self._mirror_advance()
            return

        for vb in self._blocks_in_grid_order():
            self.on_slot_finished(vb.id)

    def _update_queue_buttons(self):
        for vb in self._ctx.video_blocks:
            vb.update_queue_buttons()

    def on_slot_finished(self, block_id):
        if not self._ctx.is_queue_mode:
            return

        vb = self._ctx.video_blocks.by_id(block_id)
        if vb is None:
            return

        if self._ctx.is_queue_mirror:
            # one cell skipped: they all move on together
            self._mirror_advance()
            return

        template = self._take_next(leaving=vb)

        if template is None:
            # queue ran out and repeat is off
            vb.stop_playback()
            return

        vb.queue_load(template)

    def _take_next(self, leaving=None, extra_on_screen=(), avoid_duplicates=True):
        """Hand out the next template from the queue.

        Tries not to put a video on screen twice: if the next one in line is
        already playing in another cell (only possible with short playlists
        right after wrapping around), it looks further along the queue.
        """

        total = len(self._queue)
        if total == 0:
            return None

        if self._cursor >= total:
            if not self._is_repeat:
                return None
            # every video had its turn: next round, freshly shuffled
            self._start_new_round()

        if not avoid_duplicates:
            template = self._queue[self._cursor]
            self._cursor += 1
            return template

        on_screen = {
            str(vb.video_params.uri)
            for vb in self._ctx.video_blocks
            if vb is not leaving and vb.video_params is not None
        }
        on_screen.update(str(t.uri) for t in extra_on_screen)

        look_ahead = total if self._is_repeat else total - self._cursor

        for step in range(look_ahead):
            index = (self._cursor + step) % total
            template = self._queue[index]
            if str(template.uri) not in on_screen:
                self._cursor = index + 1
                return template

        # everything in the queue is on screen already
        if leaving is not None:
            # the finished cell just plays its own video again
            return _template_from(leaving.video_params)

        return None

    def _blocks_in_grid_order(self):
        order = self._ctx.commands.layout_order()
        blocks = self._ctx.video_blocks.blocks_for_ids(order)

        # anything the layout does not know about goes last
        placed = set(blocks)
        blocks.extend(vb for vb in self._ctx.video_blocks if vb not in placed)

        return blocks


def _template_from(video: Video) -> Video:
    return video.model_copy(deep=True)


def _fresh_video(template: Video) -> Video:
    """A new, independent video for a new cell, starting from the top."""

    return Video(
        uri=template.uri,
        title=template.title,
        external_audio=list(template.external_audio),
        external_subtitles=list(template.external_subtitles),
        # a queue that starts paused would never move on
        playback_state=VideoInitialState.PLAYING,
    )
