"""Re-dispatch durable pending work without requiring Celery beat to be running."""

from whatsapp_assistant.worker import recover_pending

if __name__ == "__main__":
    count = recover_pending()
    print(f"Scanned durable work for {count} businesses. No message content printed.")
