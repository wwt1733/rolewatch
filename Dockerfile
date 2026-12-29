FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN groupadd --gid 10002 svc && useradd --uid 10002 --gid svc --no-create-home --home-dir /app svc && mkdir /app/var && chown svc:svc /app/var
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY rolewatch ./rolewatch
COPY web ./web
USER 10002:10002
EXPOSE 8212
ENTRYPOINT ["python", "-m", "rolewatch"]
CMD ["serve"]
