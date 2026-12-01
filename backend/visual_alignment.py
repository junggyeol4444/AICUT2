"""Rank sampled source frames as unverified leads for an edited still.

Only derived descriptions and timestamps leave this module. Original frames
and numeric descriptors stay in memory and are never written to the project.
"""
from __future__ import annotations

import io
import math


def image_feature(frame_bytes):
    """Normalize a small grayscale spatial pattern; it is not a semantic model."""
    import numpy as np
    from PIL import Image, ImageOps

    if not frame_bytes:return None
    with Image.open(io.BytesIO(frame_bytes)) as image:
        values=np.asarray(ImageOps.grayscale(image).resize((32,18)),dtype=np.float32).reshape(-1)
    values=values-values.mean()
    magnitude=float(np.linalg.norm(values))
    # A completely uniform frame carries no spatial pattern to rank.
    if not math.isfinite(magnitude) or magnitude==0:return None
    return values/magnitude


def sample_source(duration, interval, read_frame, *, progress=None):
    """Sample every user-selected interval; never persist original frames."""
    import numpy as np

    if (type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0
            or type(interval) not in (int,float) or not math.isfinite(interval) or interval<=0):
        raise ValueError('원본 화면 검색 간격과 영상 길이를 확인하세요.')
    total=math.ceil(duration/interval)
    times=[];features=[];missing=0
    for index in range(total):
        time=index*interval
        # Failure to run the decoder is not evidence of an unusable frame.
        # Surface it immediately rather than launching it for every timestamp.
        raw=read_frame(time)
        try:feature=image_feature(raw)
        except (OSError,ValueError):feature=None
        if feature is None:missing+=1
        else:times.append(time);features.append(feature)
        if progress:progress(index+1,total)
    matrix=np.stack(features) if features else None
    return {'times':times,'features':matrix,'sampled':total,'unusable':missing}


def rank_source(index, output_frame, limit):
    """Return a user-selected number of relative leads, including equal ties."""
    import numpy as np

    if type(limit) is not int or limit<1:
        raise ValueError('표시할 화면 후보 수는 1 이상의 정수여야 합니다.')
    try:target=image_feature(output_frame)
    except (OSError,ValueError):target=None
    matrix=index.get('features');times=index.get('times',[])
    if target is None or matrix is None or not times:return []
    # Sum every row in the same order. Some BLAS matrix kernels accumulate
    # identical vectors differently by row, spuriously breaking exact ties.
    scores=np.sum(matrix*target,axis=1,dtype=np.float64)
    if len(scores)!=len(times) or not np.isfinite(scores).all():
        raise ValueError('화면 특징 비교 결과가 올바르지 않습니다.')
    order=np.argsort(-scores,kind='stable')
    count=min(limit,len(order))
    boundary=scores[order[count-1]]
    chosen=[position for position in order if scores[position]>=boundary]
    return [{'source_time_sec':float(times[int(position)]),'rank':rank+1,
             'score':float(scores[position])} for rank,position in enumerate(chosen)]
