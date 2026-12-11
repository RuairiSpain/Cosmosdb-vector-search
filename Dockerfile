FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TIKTOKEN_CACHE_DIR=/opt/tiktoken
WORKDIR /app
COPY requirements.txt pyproject.toml ./
# The tokenizer is baked into the image: chunk boundaries must not depend on a runtime download.
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"
COPY src ./src
RUN pip install --no-cache-dir --no-deps . && useradd --uid 10001 bench
COPY eval-data /data
USER bench
ENTRYPOINT ["searchbench"]
CMD ["--help"]
