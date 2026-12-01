"""Measure how the default CLAP sound descriptions rank public game sound effects.

Public sources (sparse clones are enough):
  git clone --depth 1 --filter=blob:none --sparse https://github.com/freedoom/freedoom.git  && sparse-checkout set sounds
  git clone --depth 1 --filter=blob:none --sparse https://github.com/luanti-org/minetest_game.git && sparse-checkout set --no-cone '/mods/*/sounds/*'
  git clone --depth 1 --filter=blob:none --sparse https://github.com/SuperTux/supertux.git  && sparse-checkout set data/sounds data/music

Usage:
  python scripts/measure-game-sounds.py --data DIR --model-directory DIR [--allow-download] [--speech FILE] --out OUT.json

Each effect is placed 1 s into a 5 s window (the app's default sound window), over
silence and over SuperTux game music at -12 dB relative to the effect. A target is a
hit when its description ranks first; any other game sound ranked first under a game
description is a false hit. CLAP scores are similarities, not probabilities.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.broadcast_audio_worker import DEFAULT_DESCRIPTIONS, model_scores  # noqa: E402
from backend.style_worker import load_audio_model  # noqa: E402

GAME_DESCRIPTIONS = {'blast': 'an explosion or a gunshot', 'fire': 'fire crackling', 'monster': 'a monster roaring'}


def sources(data):
    fd, mt, st = data / 'freedoom/sounds', data / 'minetest_game/mods', data / 'supertux/data'
    dflt = mt / 'default/sounds'
    targets = {
        'blast': [fd / 'dsbarexp.wav', fd / 'dsrxplod.wav', fd / 'dsfirxpl.wav', mt / 'tnt/sounds/tnt_explode.ogg',
                  st / 'sounds/explosion.wav', fd / 'dspistol.wav', fd / 'dsshotgn.wav', fd / 'dsdshtgn.wav'],
        'fire': [mt / 'fire/sounds/fire_fire.1.ogg', mt / 'fire/sounds/fire_large.ogg', mt / 'fire/sounds/fire_small.ogg'],
        'monster': [fd / 'dsbgsit1.wav', fd / 'dsposit1.wav', st / 'sounds/yeti_roar.wav'],
    }
    others = {
        'footsteps': [dflt / f'default_{name}_footstep.1.ogg' for name in ('grass', 'gravel', 'wood', 'snow', 'sand', 'hard')],
        'digging': [dflt / 'default_dig_cracky.1.ogg', dflt / 'default_dig_choppy.1.ogg', dflt / 'default_dug_node.1.ogg',
                    dflt / 'default_gravel_dig.1.ogg'],
        'glass': [dflt / 'default_break_glass.1.ogg', dflt / 'default_break_glass.2.ogg'],
        'pickup': [st / 'sounds/coin.wav', fd / 'dsitemup.wav', fd / 'dsgetpow.wav', st / 'sounds/lifeup.wav'],
        'jump': [st / 'sounds/jump.wav', st / 'sounds/bigjump.wav', fd / 'dsjump.wav'],
        'door': [mt / 'doors/sounds/doors_door_open.ogg', mt / 'doors/sounds/doors_door_close.ogg',
                 fd / 'dsdoropn.wav', fd / 'dsdorcls.wav', st / 'sounds/door.wav'],
        'water': [mt / 'env_sounds/sounds/env_sounds_water.1.ogg', st / 'sounds/splash.wav', st / 'sounds/waterfall.wav'],
        'hurt': [dflt / 'player_damage.ogg', st / 'sounds/hurt.wav', fd / 'dsplpain.wav'],
        'victory': [st / 'music/misc/leveldone.ogg', st / 'sounds/tada.ogg'],
    }
    music = [st / 'music/forest/clavelian_march.ogg', st / 'music/misc/calm_ocean.ogg']
    return targets, others, music


def decode(path, seconds=None, skip=0):
    command = ['ffmpeg', '-v', 'error', '-ss', str(skip), '-i', str(path), '-ac', '1', '-ar', '48000']
    if seconds:
        command += ['-t', str(seconds)]
    raw = subprocess.run(command + ['-f', 'f32le', 'pipe:1'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype='<f4').copy()


def place(effect, background=None, length=5.0, offset=1.0):
    total, start = int(length * 48000), int(offset * 48000)
    out = np.zeros(total, dtype=np.float32) if background is None else background[:total].copy()
    effect = effect[:total - start] / (np.abs(effect).max() or 1.0) * 0.8
    if background is not None:
        loud = np.abs(effect) > 0.02
        effect_rms = np.sqrt(np.mean(effect[loud] ** 2)) if loud.any() else 1e-9
        out *= effect_rms / (np.sqrt(np.mean(out ** 2)) or 1e-9) * 10 ** (-12 / 20)
    out[start:start + len(effect)] += effect
    return np.clip(out, -1, 1).astype(np.float32)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', required=True, type=Path)
    parser.add_argument('--model-directory', required=True)
    parser.add_argument('--allow-download', action='store_true')
    parser.add_argument('--speech', help='optional speech recording used as a control (5 s from 30 s)')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    targets, others, music = sources(args.data)
    missing = [str(path) for group in (*targets.values(), *others.values(), music) for path in group if not path.is_file()]
    if missing:
        raise SystemExit('missing files: ' + ', '.join(missing))
    processor, model = load_audio_model({'model_download_directory': args.model_directory,
                                         'allow_audio_model_download': args.allow_download})
    descriptions = list(DEFAULT_DESCRIPTIONS)
    game = set(GAME_DESCRIPTIONS.values())
    top = lambda samples: model_scores(samples, processor, model, descriptions)[0]['description']  # noqa: E731
    report = {'descriptions': descriptions}
    for condition, background in (('silence', None), ('music', decode(music[0], 6))):
        rows = {}
        for key, paths in targets.items():
            ranked = [top(place(decode(path), background)) for path in paths]
            rows[key] = {'hits': sum(item == GAME_DESCRIPTIONS[key] for item in ranked), 'total': len(paths),
                         'first': ranked}
        wrong = []
        for key, paths in others.items():
            for path in paths:
                first = top(place(decode(path), background))
                if first in game:
                    wrong.append(f'{key}/{path.name}->{first}')
        rows['false_hits'] = {'count': len(wrong), 'of': sum(map(len, others.values())), 'items': wrong}
        report[condition] = rows
        print(condition, {key: f"{row['hits']}/{row['total']}" for key, row in rows.items() if key != 'false_hits'},
              f"false {len(wrong)}/{rows['false_hits']['of']}", flush=True)
    controls = {'music_only_1': decode(music[1], 5), 'music_only_2': decode(music[0], 5)}
    if args.speech:
        controls['speech'] = decode(args.speech, 5, 30)
    report['controls'] = {key: top(samples) for key, samples in controls.items()}
    print('controls', report['controls'], flush=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
