FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY fleet fleet
RUN useradd --create-home monitor && mkdir /data && chown monitor /data
USER monitor
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=1m --start-period=2m CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health')"
CMD ["python", "-m", "fleet", "--file", "/data/fleet.yaml", "watch", "--host", "0.0.0.0"]
