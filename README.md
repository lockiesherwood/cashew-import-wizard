# Cashew Import Wizard

A web-based tool for importing, categorizing, and exporting financial transactions with AI-assisted categorization and bulk editing features, built for use with the [Cashew Finance](https://github.com/jameskokoska/Cashew) app.

---

**Credit:** This project is inspired by and designed for use with the open-source [Cashew Finance](https://github.com/jameskokoska/Cashew) personal finance app by jameskokoska. However, Cashew Import Wizard is an independent project and is **not officially affiliated with, maintained by, or endorsed by Cashew Finance or its authors**.

If you are looking for the main Cashew app, visit: https://github.com/jameskokoska/Cashew

---

## Features

- Import transactions from CSV or SQL database files
- AI-powered transaction categorization (Ollama LLM)
- Bulk assign categories with a modern Quick Assign overlay
- Review and edit transactions before export
- Export to Cashew-compatible CSV format
- Persistent learned mappings (via Docker volume)

## Getting Started

### Prerequisites

- Docker and Docker Compose
- (Optional) Python 3.10+ for local development

### Running with Docker

1. Clone the repository:
   ```sh
   git clone https://github.com/lockiesherwood/cashew-import-wizard.git
   cd cashew-import-wizard
   ```
2. Build and start the app:
   ```sh
   docker compose up --build -d
   ```
3. Open your browser to `http://<server-ip>:5000`

### Local Development (Python)

1. Install dependencies:
   ```sh
   pip install -r requirements.txt
   ```
2. Run the app:
   ```sh
   flask run
   ```

## Usage

- Upload your transaction file (CSV or SQL)
- Review and categorize transactions
- Use Quick Assign for bulk category assignment
- Export the cleaned data for Cashew

## Data Persistence

- Learned mappings are stored in a Docker volume (`wizard_data`) and persist across rebuilds.

## License

MIT

---

For issues or feature requests, open an issue on GitHub.
