FROM python:3.12-slim
WORKDIR /app
COPY protocol.py server.py ./
EXPOSE 5555
USER nobody
CMD ["python", "-u", "server.py", "--host", "0.0.0.0", "--port", "5555"]
