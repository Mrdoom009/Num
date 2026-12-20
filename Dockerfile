# Use the latest Python 3.12 slim image
FROM python:3.12-slim

# Set the working directory
WORKDIR /bot

# Install system dependencies needed for tgcrypto
RUN apt-get update && apt-get install -y gcc python3-dev && rm -rf /var/lib/apt/lists/*

# Copy requirements first for faster Docker layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the bot files
COPY . .

# Expose port 8000 for the Flask health check endpoint
EXPOSE 8000

# Run the Rich Course Organizer bot
CMD ["python", "bot.py"]
