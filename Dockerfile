# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm

LABEL org.opencontainers.image.source="https://github.com/marcjazz/vstudio" \
      org.opencontainers.image.description="Zero-Python HyperFrames video studio MCP server" \
      org.opencontainers.image.licenses="MIT" \
      io.modelcontextprotocol.server.name="io.github.marcjazz/vstudio"

ARG INSTALL_EXTRAS=""

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    STUDIO_HOME=/studio \
    STUDIO_MCP_HOST=0.0.0.0 \
    STUDIO_MCP_PORT=8765

# System tools, FFmpeg, fonts, and Chromium/Playwright runtime libraries
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    ffmpeg \
    fonts-dejavu-core \
    fonts-liberation \
    git \
    gnupg \
    libasound2 \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libcairo2 \
    libcups2 \
    libdbus-1-3 \
    libdrm2 \
    libgbm1 \
    libglib2.0-0 \
    libnspr4 \
    libnss3 \
    libpango-1.0-0 \
    libx11-xcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxkbcommon0 \
    libxrandr2 \
    && rm -rf /var/lib/apt/lists/*

# Node.js 22 LTS + HyperFrames CLI + shared Chromium binary
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g hyperframes \
    && npm cache clean --force \
    && mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}" \
    && npx --yes playwright install --with-deps chromium || true \
    && chmod -R a+rX "${PLAYWRIGHT_BROWSERS_PATH}"

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

# Install base server + Edge TTS, plus optional extras (e.g. INSTALL_EXTRAS="voice,sync")
RUN pip install --no-cache-dir edge-tts . \
    && if [ -n "${INSTALL_EXTRAS}" ]; then pip install --no-cache-dir ".[${INSTALL_EXTRAS}]"; fi

# Non-root user owning persistent studio data directory
RUN useradd --create-home --uid 1000 --shell /bin/bash studio \
    && mkdir -p /studio \
    && chown -R studio:studio /studio /app

VOLUME ["/studio"]
WORKDIR /studio
EXPOSE 8765
USER studio

ENTRYPOINT ["vstudio"]
