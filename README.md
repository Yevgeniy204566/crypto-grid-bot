# 🤖 Crypto Grid Trading Bot (Gate.io)

An automated algorithmic trading bot for cryptocurrency spot markets, developed with Python. The bot implements a dynamic grid strategy with One-Cancels-the-Other (OCO) logic and asymmetric sell cascades.

## 🚀 Key Features
* **Exchange Integration:** High-performance connection to Gate.io via `ccxt`.
* **Smart Grid Logic:** Dynamic buy/sell order placement based on configurable percentage steps.
* **Profit Tracking:** Automated profit calculation with centralized logging.
* **Resilience:** JSON-based state management allows the bot to resume operations after a restart or crash.
* **Financial Precision:** Built with the `decimal` module to ensure calculation accuracy.

## 🛠️ Technical Stack
* **Language:** Python 3.9+
* **Libraries:** `ccxt`, `configparser`, `dataclasses`, `logging`

## ⚙️ How to Run
1. Clone the repository.
2. Install dependencies: `pip install ccxt`.
3. Rename `config.example.ini` to `config.ini` and add your **private** API keys.
4. Start the bot: `python main.py`

*Note: This project is for portfolio purposes. Use at your own risk.*