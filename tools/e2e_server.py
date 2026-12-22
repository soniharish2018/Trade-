"""Run the real backend with its clock moved by FAKE_OFFSET_S, for rehearsals outside market hours."""

import os
from datetime import timedelta

import app.domain as d

_offset = timedelta(seconds=float(os.environ.get("FAKE_OFFSET_S", "0")))
_real = d.utcnow
d.utcnow = lambda: _real() + _offset  # every module imports utcnow after this line

import uvicorn

uvicorn.run("app.main:app", host="127.0.0.1", port=8000, log_level="info", lifespan="on")
