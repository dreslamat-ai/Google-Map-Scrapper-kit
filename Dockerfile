# Custom build: pre-installs the Playwright driver so no CDN download is needed.
# 
# Root cause: playwright-1.57.0-linux.zip was removed from playwright.azureedge.net.
# The gosom scraper tries to download it on every job → fails with 404.
#
# Fix: Install playwright@1.57.0 via npm, create a symlink to the package so that
# playwright-go finds the expected "package/cli.js", and set PLAYWRIGHT_NODEJS_PATH
# and PLAYWRIGHT_DRIVER_PATH so that it doesn't try to download anything.

# Pin the upstream image for reproducible builds. The Playwright driver below is pinned to
# 1.57.0, so an upstream release that moves to another Playwright version would break an
# unpinned ":latest" build. To pin the image you currently run, get its digest with
#   docker image inspect gosom/google-maps-scraper:latest --format '{{index .RepoDigests 0}}'
# and set SCRAPER_IMAGE=gosom/google-maps-scraper@sha256:... in .env (see .env.example).
ARG SCRAPER_IMAGE=gosom/google-maps-scraper:latest
FROM ${SCRAPER_IMAGE}

# Install Node.js runtime (Debian 13 trixie repos)
RUN apt-get update -q && \
    apt-get install -yq --no-install-recommends nodejs npm && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Install playwright@1.57.0 via npm (still on npm registry)
RUN npm install -g playwright@1.57.0

# Set environment variables for playwright-go to locate the driver and node
ENV PLAYWRIGHT_DRIVER_PATH=/playwright-driver
ENV PLAYWRIGHT_NODEJS_PATH=/usr/bin/node
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Create driver directory and link package so playwright-go finds package/cli.js
RUN mkdir -p /playwright-driver && \
    ln -s /usr/local/lib/node_modules/playwright /playwright-driver/package

# Pre-install Chromium browser so no download is needed at job runtime.
# By default the browser comes from Playwright's official download servers. Only if those are
# unreachable from your network, opt in to a mirror YOU trust at build time, e.g.
#   PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright docker compose build
# (a mirror serves the browser binary that will process your scraping, so choose deliberately).
ARG PLAYWRIGHT_DOWNLOAD_HOST=
RUN if [ -z "$PLAYWRIGHT_DOWNLOAD_HOST" ]; then unset PLAYWRIGHT_DOWNLOAD_HOST; fi && \
    /usr/bin/node /usr/local/lib/node_modules/playwright/cli.js install chromium --with-deps

