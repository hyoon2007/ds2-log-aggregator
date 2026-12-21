FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
RUN python -m pip install --no-cache-dir boto3==1.44.22
COPY aggregate.py archive.py checkpoint.py control.py gateway.py main.py stream.py ./
USER 1000:1000
ENTRYPOINT ["python", "-B", "-u", "/app/main.py"]
