"""Stream timestamped CLAP observations from already-extracted PCM tracks.

Scores compare audio with text descriptions; they are not probabilities, event
boundaries, or editorial decisions. No model is downloaded without an explicit
``--allow-download`` flag.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import wave
from pathlib import Path

if __package__:
    from .style_worker import load_audio_model, audio_model_window_limit
else:
    from style_worker import load_audio_model, audio_model_window_limit


# Game descriptions were kept only where public game sound effects (Freedoom,
# Minetest Game, SuperTux) ranked them first, measured with
# scripts/measure-game-sounds.py on 2026-12-01 in 5 s windows: over silence /
# over game music, blasts 8/8 and 6/8, fire 3/3 and 3/3, monster roars 2/3 and
# 2/3; 4 of 32 other game sounds were wrongly ranked first under one of them in
# each condition (door slams and waterfalls as blasts, a few as fire). Plain
# speech and game music still ranked 'a person speaking' / 'video game audio'
# first. Footsteps, digging, glass, pickups, jumps, doors, water, pain and
# victory jingles were confused too often and are left out.
DEFAULT_DESCRIPTIONS = (
    'a person speaking', 'laughter', 'applause', 'background music',
    'a short sound effect', 'video game audio', 'ambient noise', 'silence',
    'a person screaming', 'people cheering',
    'an explosion or a gunshot', 'fire crackling', 'a monster roaring',
)


def parse_track(value):
    index, separator, name = value.partition(':')
    if not separator or not index.isdecimal() or not name:
        raise ValueError('오디오 트랙은 번호:파일 경로 형식이어야 합니다.')
    path=Path(name).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f'오디오 분석 파일을 찾을 수 없습니다: {path}')
    return int(index),path


def model_scores(samples, processor, model, descriptions):
    import torch
    inputs=processor(text=list(descriptions),audio=samples,sampling_rate=48000,
                     return_tensors='pt',padding=True)
    device=getattr(model,'device','cpu')
    if str(device)!='cpu':inputs=inputs.to(device)
    with torch.inference_mode():
        values=model(**inputs).logits_per_audio[0].tolist()
    if len(values)!=len(descriptions) or any(not math.isfinite(float(value)) for value in values):
        raise ValueError('소리 모델의 후보 점수가 올바르지 않습니다.')
    return [{'description':description,'score':float(value)} for description,value in
            sorted(zip(descriptions,values),key=lambda item:item[1],reverse=True)]


def _mono_samples(raw, width, channels):
    import numpy as np
    if width not in (1,2,4) or channels<1:
        raise ValueError('소리 분석은 8·16·32비트 PCM 오디오만 지원합니다.')
    samples=np.frombuffer(raw,dtype={1:'u1',2:'<i2',4:'<i4'}[width])
    if len(samples)%channels:
        raise ValueError('오디오 프레임이 중간에 끊어져 분석을 중단했습니다.')
    values=samples.astype(np.float32)
    if width==1: values-=128
    values/=float(1 << (width*8-1))
    return values.reshape(-1,channels).mean(axis=1,dtype=np.float32)


def analyze(args):
    tracks=[parse_track(value) for value in args.audio]
    if not tracks or len({index for index,_ in tracks})!=len(tracks):
        raise ValueError('오디오 트랙은 하나 이상이어야 하며 번호가 중복될 수 없습니다.')
    start,end,window=args.start_sec,args.end_sec,args.window_sec
    if (not all(math.isfinite(value) for value in (start,end,window))
            or start<0 or end<=start or window<=0):
        raise ValueError('소리 분석 구간과 간격을 확인하세요.')
    descriptions=args.label if args.label else list(DEFAULT_DESCRIPTIONS)
    if any(not isinstance(value,str) or not value.strip() for value in descriptions):
        raise ValueError('소리 후보 설명은 비어 있을 수 없습니다.')
    if len(set(descriptions))!=len(descriptions):
        raise ValueError('같은 소리 후보 설명을 중복 입력할 수 없습니다.')
    request={'model_download_directory':args.model_directory,
             'allow_audio_model_download':bool(args.allow_download)}
    processor,model=load_audio_model(request)
    device=getattr(args,'device','cpu')
    if device not in ('cpu','cuda'):raise ValueError('소리 분석 장치는 CPU 또는 CUDA여야 합니다.')
    if device=='cuda':
        import torch
        if not torch.cuda.is_available():raise ValueError('선택한 CUDA 장치를 사용할 수 없습니다. 실행 환경을 확인하세요.')
        model=model.to('cuda')
    limit_sec=audio_model_window_limit(processor)
    limit_samples=int(processor.feature_extractor.nb_max_samples)
    if window*48000<1:
        raise ValueError('소리 분석 간격은 오디오 한 샘플보다 짧을 수 없습니다.')
    requested_step=max(1,math.floor(window*48000))
    step=min(requested_step,limit_samples)
    observations=[]
    for track_index,path in tracks:
        with wave.open(str(path),'rb') as stream:
            rate=stream.getframerate();width=stream.getsampwidth();channels=stream.getnchannels()
            if rate!=48000 or stream.getcomptype()!='NONE':
                raise ValueError('방송 소리 분석에는 48kHz PCM 트랙이 필요합니다. 원본 오디오를 다시 추출하세요.')
            total=stream.getnframes()
            first=math.ceil(start*rate);last=math.ceil(end*rate)
            cursor=min(first,total);last_available=min(last,total)
            stream.setpos(cursor)
            while cursor<last_available:
                count=min(step,last_available-cursor)
                raw=stream.readframes(count)
                frame_bytes=width*channels
                if len(raw)!=count*frame_bytes:
                    raise ValueError('오디오 트랙이 예상보다 일찍 끝났습니다. 잘린 분석 결과는 저장하지 않습니다.')
                samples=_mono_samples(raw,width,channels)
                if len(samples)!=count or len(samples)>limit_samples:
                    raise ValueError('오디오 모델 입력 샘플 수가 올바르지 않습니다.')
                scores=model_scores(samples,processor,model,descriptions)
                window_start=start if cursor==first else cursor/rate
                cursor+=count
                window_end=end if cursor==last else min(end,cursor/rate)
                if window_end<=window_start:
                    raise ValueError('오디오 관찰 시각이 올바르지 않습니다.')
                observations.append({'kind':'AUDIO_TEXT_SIMILARITY','track_index':track_index,
                    'start_sec':window_start,'end_sec':window_end,'confidence':None,
                    'payload':{'ranked_descriptions':scores,'score_is_probability':False,
                        'basis':'clap_audio_text_similarity','sampling_rate':rate,
                        'source_channels':channels,'channel_mix':'mono_average' if channels>1 else 'mono',
                        'model_window_limit_sec':limit_sec,
                        'limitation':'소리 후보와의 유사도이며 소리 종류·발생 시점·사건·감정을 확정하지 않습니다. 분석 창보다 짧은 소리는 구분되지 않을 수 있습니다.'}})
            coverage_end=max(start,min(end,total/rate))
            if coverage_end<end:
                observations.append({'kind':'AUDIO_COVERAGE_GAP','track_index':track_index,
                    'start_sec':coverage_end,'end_sec':end,'confidence':None,
                    'payload':{'reason':'추출된 오디오 트랙이 이 시점에 끝나 이후 구간의 소리를 분석하지 못했습니다.',
                               'limitation':'누락 구간은 무음이나 콘텐츠 없음으로 판단하지 않습니다.'}})
    output=Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True,exist_ok=True)
    temporary=output.with_suffix(output.suffix+'.tmp')
    temporary.write_text(json.dumps({'observations':observations},ensure_ascii=False,allow_nan=False),encoding='utf-8')
    os.replace(temporary,output)


def main():
    parser=argparse.ArgumentParser(description='방송의 소리와 설명 사이의 유사도를 분석합니다.')
    parser.add_argument('--audio',action='append',default=[],required=True,help='트랙 번호:PCM WAV 경로')
    parser.add_argument('--start-sec',type=float,required=True)
    parser.add_argument('--end-sec',type=float,required=True)
    parser.add_argument('--window-sec',type=float,required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--model-directory',required=True)
    parser.add_argument('--allow-download',action='store_true')
    parser.add_argument('--device',choices=('cpu','cuda'),default='cpu')
    parser.add_argument('--label',action='append',help='비교할 소리 설명; 여러 번 지정 가능')
    analyze(parser.parse_args())


if __name__=='__main__':
    main()
