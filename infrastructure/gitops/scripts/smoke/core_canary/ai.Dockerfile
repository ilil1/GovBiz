# Reuse a local AI runtime, tokenizer and PII model. The document converters are unused.
ARG AI_RUNTIME=govbiz/ai-service:unpublished
FROM ${AI_RUNTIME} AS dependencies
FROM python:3.12-slim-bookworm
ENV PATH="/app/.venv/bin:${PATH}" KOMASK_MODEL_DIR=/opt/komask TIKTOKEN_CACHE_DIR=/app/tokenizer-cache PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --from=dependencies /app/.venv /app/.venv
COPY --from=dependencies /opt/komask /opt/komask
COPY --from=dependencies /app/tokenizer-cache /app/tokenizer-cache
COPY backend/ai-service/app /app/app
COPY packages/govbiz-ai-runtime/src/govbiz_ai_runtime /app/govbiz_ai_runtime
USER 10001
