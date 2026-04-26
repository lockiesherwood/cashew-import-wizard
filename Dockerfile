FROM python:3.12-slim-bookworm

# Reduce vulnerabilities: update system and remove build deps
RUN apt-get update && apt-get upgrade -y && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


# Copy application files directly into WORKDIR so sibling imports work
COPY app/ .

# Run with gunicorn
EXPOSE 5000
ENV FLASK_ENV=production

CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "0", "main:app"]
