FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
RUN useradd -m app && mkdir -p /srv/data && chown -R app /srv
USER app
ENV PORT=8000
CMD ["sh","-c","uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
