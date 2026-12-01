from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

from .database import Database
from .editor_export import editor_frame_rate, export_editor_bundle
from .editor_subtitles import prepare_editor_subtitles
from .editor_audio import prepare_editor_music, prepare_editor_sound_effects
from .pipeline import PipelineManager
from .output_destination import output_directory
from .timeline_clock import learned_cue_clock


def editor_audio_cues(cues, active_cuts, clock):
    mapped = []
    for cue in cues:
        start, end = learned_cue_clock({**cue, 'clock_basis': 'retained_source_cuts'}, active_cuts, clock)
        mapped.append({**cue, 'start_sec': start, 'end_sec': end})
    return mapped


def editor_environment() -> tuple[dict, str | None]:
    """Load the same optional model configuration for every in-editor adapter."""
    options_path = os.environ.get("AICUT_EDITOR_OPTIONS")
    options = json.loads(Path(options_path).expanduser().read_text(encoding="utf-8")) if options_path else {}
    if not isinstance(options, dict):
        raise ValueError("AICUT_EDITOR_OPTIONS JSON의 최상위 값은 객체여야 합니다.")
    return options, os.environ.get("AICUT_EDITOR_MANIFEST")


class InEditorBridge:
    """Embed AICUT inside editor Python hosts; no separately launched API server is required."""

    def __init__(
        self, workspace: str | Path, *,
        pipeline_factory: Callable[[Database], PipelineManager] = PipelineManager,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.database = Database(self.workspace / "aicut-editor.sqlite3")
        self.pipeline_factory = pipeline_factory

    def analyze_selected_media(
        self, media_path: str, *, options: dict | None = None,
        manifest_path: str | None = None, fps=30,
    ) -> dict:
        source = Path(media_path).expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"선택한 편집기 미디어를 찾을 수 없습니다: {source}")
        fps = editor_frame_rate(fps)
        project = self.database.create_project({"file_path": str(source), "name": source.stem})
        self.database.run_options(project['project_id'],options or {})
        manager = self.pipeline_factory(self.database)
        try:
            state = manager.run_sync(
                project["project_id"], manifest_path, options=options, resume=True,
            )
        finally:
            manager.shutdown()
        current_project = self.database.get_project(project['project_id'])
        if state.get('failed') or current_project['status'] == 'FAILED':
            raise RuntimeError(current_project.get('error_message') or '편집기 분석 또는 영상 저장에 실패했습니다.')
        exports = []
        selected_output = (options or {}).get('render_output_directory')
        music_root = (output_directory(selected_output) / 'AICUT 편집 자료' if selected_output
                      else self.workspace / 'exports')
        for episode in self.database.list_episodes(project["project_id"]):
            if (episode.get('metadata') or {}).get('basic_edit_rejection'):
                continue
            cuts = self.database.get_timeline(episode['episode_id'])
            export_directory = self.workspace / 'exports' / episode['episode_id']
            style_plan = (episode.get('metadata') or {}).get('style_edit_plan') or {}
            bundle = export_editor_bundle(str(source), cuts, export_directory, fps=fps, title=episode['episode_id'],
                                          cross_transitions=style_plan.get('cross_transitions', []))
            active = [cut for cut in cuts if cut.get('pacing_mode') != 'CUT']
            frame_counts = [cut['frame_count'] for cut in bundle['frame_cuts']]
            clock = fps, frame_counts
            total_frames = sum(frame_counts)
            audio_directory = music_root / episode['episode_id']
            music = prepare_editor_music(editor_audio_cues(style_plan.get('music_cues', []), active, clock),
                                         audio_directory / 'music', fps, total_frames)
            sounds = prepare_editor_sound_effects(editor_audio_cues(style_plan.get('sound_effect_cues', []), active, clock),
                                                  audio_directory / 'sound-effects', fps, total_frames)
            exports.append({
                "editing_style": self.database.analysis_input(project['project_id']).get('editing_style'),
                "rendered_path": episode.get('output_mp4_path') if episode.get('render_status')=='COMPLETE' else None,
                "style_edit_plan": style_plan,
                "learning_effect_application": (episode.get('metadata') or {}).get('learning_effect_application', []),
                "music_clips": music,
                "sound_effect_clips": sounds,
                "editor_subtitles": prepare_editor_subtitles(episode, audio_directory, fps, total_frames)
                    if (options or {}).get('editor_subtitles') else None,
                "style_application": {'planning': True,
                    'resolve_workflow_support': ['cuts', 'zoom', 'fade_in', 'fade_out', 'music_track', 'sound_effect_tracks', 'generated_subtitle_srt', 'playback_rate_via_fcpxml'],
                    'native_timeline': 'adapter dependent; subtitle placement requires host confirmation'},
                "episode_id": episode["episode_id"],
                "source_file": str(source),
                "cuts": cuts,
                **bundle,
            })
        return {
            "project_id": project["project_id"], "project": self.database.get_project(project["project_id"]),
            "pipeline": state, "editor_exports": exports,
        }
