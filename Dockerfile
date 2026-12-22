FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app

# Exact versions first, so that a change in the code does not install them again.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-deps .

RUN useradd --create-home dashboard
COPY container-start.sh /usr/local/bin/container-start
ENV LLM_MONITORING_DB=/data/llm-monitoring.db HOME=/home/dashboard

ENTRYPOINT ["sh", "/usr/local/bin/container-start"]
CMD ["python", "-m", "llm_monitoring", "serve", "--host", "0.0.0.0"]
