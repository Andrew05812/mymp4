FROM python:3.12-slim
WORKDIR /work
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
CMD ["python", "tests/e2e/fixture_app.py", "--port", "8092", "--workdir", "/tmp/qa352"]
