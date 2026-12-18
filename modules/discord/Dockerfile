FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml module.json README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

ENV DISCORD_API_HOST=127.0.0.1
ENV DISCORD_API_PORT=8431

CMD ["python", "-m", "baymax_discord"]
