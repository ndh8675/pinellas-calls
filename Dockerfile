FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py geocache.json ./
COPY static ./static
RUN useradd -m app && chown -R app /app
USER app
EXPOSE 8080
CMD ["python", "server.py"]
