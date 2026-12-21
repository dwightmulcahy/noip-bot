FROM python:3.15.3-slim-bookworm@sha256:703fe652e2a2e47adbeaad9e7513221004a80f013c7c2e01a5ddccf2854c43cc

# chromium-driver installs to /usr/bin/chromedriver, which the app already
# tries first (see noip_renew/noip_renew.py). Debian keeps chromium and
# chromium-driver version-matched, so no separate driver-download step
# is needed here.
RUN apt-get update && apt-get install -y --no-install-recommends \
        apt \
        libapt-pkg6.0 \
        libexpat1 \
        chromium \
        chromium-driver \
        fonts-liberation \
        libpam-modules \
        libpam-modules-bin \
        libpam-runtime \
        libpam0g \
        libpcre2-8-0 \
        libzstd1 \
        login \
        passwd \
        zlib1g \
        libssl3 \
        perl-base \
        tzdata \
    && installed_pcre2="$(dpkg-query -W -f='${Version}' libpcre2-8-0)" \
    && dpkg --compare-versions "$installed_pcre2" ge "10.42-1+deb12u1" \
    && installed_ssl="$(dpkg-query -W -f='${Version}' libssl3)" \
    && dpkg --compare-versions "$installed_ssl" ge "3.0.22-1~deb12u2" \
    && installed_perl="$(dpkg-query -W -f='${Version}' perl-base)" \
    && dpkg --compare-versions "$installed_perl" ge "5.36.0-7+deb12u4" \
    && installed_apt="$(dpkg-query -W -f='${Version}' apt)" \
    && dpkg --compare-versions "$installed_apt" ge "2.6.2" \
    && installed_libapt="$(dpkg-query -W -f='${Version}' libapt-pkg6.0)" \
    && dpkg --compare-versions "$installed_libapt" ge "2.6.2" \
    && installed_expat="$(dpkg-query -W -f='${Version}' libexpat1)" \
    && dpkg --compare-versions "$installed_expat" ge "2.5.0-1+deb12u6" \
    && installed_chromium="$(dpkg-query -W -f='${Version}' chromium)" \
    && dpkg --compare-versions "$installed_chromium" ge "156.0.8078.114-1~deb12u1" \
    && v="$(dpkg-query -W -f='${Version}' libpam-modules)" \
    && dpkg --compare-versions "$v" ge "1.5.2-6+deb12u3" \
    && v="$(dpkg-query -W -f='${Version}' libpam-modules-bin)" \
    && dpkg --compare-versions "$v" ge "1.5.2-6+deb12u3" \
    && v="$(dpkg-query -W -f='${Version}' libpam-runtime)" \
    && dpkg --compare-versions "$v" ge "1.5.2-6+deb12u3" \
    && v="$(dpkg-query -W -f='${Version}' libpam0g)" \
    && dpkg --compare-versions "$v" ge "1.5.2-6+deb12u3" \
    && v="$(dpkg-query -W -f='${Version}' libzstd1)" \
    && dpkg --compare-versions "$v" ge "1.5.4+dfsg2-5+deb12u1" \
    && v="$(dpkg-query -W -f='${Version}' zlib1g)" \
    && dpkg --compare-versions "$v" ge "1:1.2.13.dfsg-1+deb12u1" \
    && v="$(dpkg-query -W -f='${Version}' login)" \
    && dpkg --compare-versions "$v" ge "1:4.13.1+dfsg1-0+deb12u1" \
    && v="$(dpkg-query -W -f='${Version}' passwd)" \
    && dpkg --compare-versions "$v" ge "1:4.13.1+dfsg1-0+deb12u1" \
    && rm -rf /var/lib/apt/lists/*

# Selenium looks for a binary named "chrome"/"google-chrome" by default;
# Debian's package is named "chromium", so point it there explicitly.
ENV CHROME_BIN=/usr/bin/chromium \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/noipbot \
    XDG_CACHE_HOME=/tmp/noipbot-cache \
    XDG_CONFIG_HOME=/tmp/noipbot-config \
    BIND_ADDR=0.0.0.0 \
    PORT=8080 \
    TZ=America/Costa_Rica \
    SCREENSHOT_DIR=/app/data/screenshots \
    STATE_FILE=/app/data/state.json \
    RUN_LOCK_FILE=/app/data/renewal.run.lock \
    LOG_LEVEL=INFO \
    HEADLESS=true \
    CHROMEDRIVER_BIN=/usr/bin/chromedriver \
    CHROMEDRIVER_LOG=/app/data/chromedriver.log \
    DRY_RUN=false \
    SKIP_INITIAL_RUN=false \
    MAX_CHECK_INTERVAL_DAYS=5 \
    NOTIFICATION_TIMEOUT_SECONDS=30 \
    STATUS_TOKEN="" \
    STATUS_LOGIN_EMAIL="" \
    STATUS_COOKIE_SECURE=false

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

RUN mkdir -p /app/data/screenshots \
    && useradd --system --uid 10001 --create-home noipbot \
    && chown -R noipbot:noipbot /app

COPY --chown=noipbot:noipbot . .

# Release notes for the dashboard's "What's new" panel (base64 JSON from
# scripts/build_changelog.py, set by the release workflow); none in dev builds
ARG CHANGELOG_B64=
RUN if [ -n "${CHANGELOG_B64}" ]; then printf '%s' "${CHANGELOG_B64}" | base64 -d > /app/changelog.json; fi

# Declared late: CI passes a per-commit value, which would bust every layer below an early ARG
ARG APP_VERSION=0.0.0-dev
ENV APP_VERSION=${APP_VERSION}

USER 10001:10001

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)" || exit 1

STOPSIGNAL SIGINT

CMD ["python3", "noip_bot.py"]
