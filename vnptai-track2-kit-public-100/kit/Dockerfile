FROM python:3.12-slim-bookworm AS task-build
WORKDIR /build
COPY build_runtime.py task-requirements.txt ./
RUN python build_runtime.py --pip

FROM python:3.12-slim-bookworm
WORKDIR /harness
ENV PYTHONDONTWRITEBYTECODE=1 LITELLM_LOCAL_MODEL_COST_MAP=True
COPY requirements.txt ./
RUN pip install --no-cache-dir --no-compile -r requirements.txt
COPY --from=task-build /build/.task-runtime ./.task-runtime
COPY task-requirements.txt ./
COPY team_agent/ ./team_agent/
