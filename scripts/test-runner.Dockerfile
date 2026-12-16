FROM python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
ARG DEBIAN_SNAPSHOT=20261216T000000Z
RUN sed -i -e "s|http://deb.debian.org/debian-security|https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}|g" -e "s|http://deb.debian.org/debian|https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}|g" /etc/apt/sources.list.d/debian.sources
RUN apt-get -o Acquire::Check-Valid-Until=false update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
COPY kubernetes/platform/validation-requirements.lock /tmp/validation-requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/validation-requirements.lock && pip check && python -m pip uninstall -y pip && python -c "import shutil, sysconfig; shutil.rmtree(sysconfig.get_path('stdlib') + '/ensurepip', ignore_errors=True)"
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
