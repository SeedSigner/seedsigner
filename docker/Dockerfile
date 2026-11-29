# Same CPython as .python-version / SeedSigner OS
FROM python:3.12.10-bookworm

# zbar (QR decoding) and git (pyproject pins pyzbar/urtypes by git commit)
RUN apt-get -qq update
RUN apt-get -y -qq install zbar-tools git

# uv, pinned by version and image digest
COPY --from=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f /uv /uvx /bin/

# Keep the venv outside the repository bind mount so it survives mounting the checkout.
# Always use the image's interpreter; never download a managed CPython.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV UV_PYTHON_DOWNLOADS=never
ENV PATH="/opt/venv/bin:${PATH}"

# Pre-install the locked dependencies (runtime + default `dev` group) into the image;
# docker/setup.sh adds the editable project install once the checkout is mounted.
WORKDIR /build
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project
RUN rm -rf /build

# set working dir
WORKDIR /seedsigner
