FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TASET_HOME=/var/lib/taset
WORKDIR /opt/neo
COPY pyproject.toml .
COPY taset_neo ./taset_neo
RUN python -m pip install --no-cache-dir . \
 && useradd --system --uid 10001 --create-home taset \
 && install -d -o taset -g taset -m 0700 /var/lib/taset
USER 10001
EXPOSE 8801
ENTRYPOINT ["taset"]
CMD ["--help"]
