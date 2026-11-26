"""
Entry point for ML service
"""
import os
from dotenv import load_dotenv
from app import create_app

# Load environment variables from .env file
load_dotenv()

app = create_app()

if __name__ == '__main__':
    port = int(os.getenv('ML_SERVICE_PORT', 5020))
    debug = os.getenv('FLASK_ENV', 'production') == 'development'

    print(f"Starting ML Service on port {port}...")
    print(f"Debug mode: {debug}")

    app.run(
        host='0.0.0.0',
        port=port,
        debug=debug
    )
