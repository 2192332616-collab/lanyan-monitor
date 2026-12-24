FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV PORT=7860

COPY . /app

EXPOSE 7860

# 纯标准库实现，无需 pip install
CMD ["python", "server.py", "--port", "7860", "--no-db"]
