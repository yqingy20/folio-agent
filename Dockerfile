FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FOLIO_MODE=public FOLIO_DB=/data/desk.sqlite
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 folio && install -d -m 0700 -o folio -g folio /data
COPY app.py demo_operator.py model_connection.py gemini_connection.py openrouter_login.py ./
COPY deploy/container_entrypoint.py ./container_entrypoint.py
COPY retail ./retail
COPY data ./data
COPY .streamlit ./.streamlit
USER folio
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health',timeout=4)"
ENTRYPOINT ["python","/app/container_entrypoint.py"]
CMD ["python","-m","streamlit","run","app.py","--server.address","0.0.0.0","--server.port","8501","--server.headless","true","--browser.gatherUsageStats","false"]
