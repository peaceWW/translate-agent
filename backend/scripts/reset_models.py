"""Reset all account model configurations using the configured database.

Run from backend: python -m scripts.reset_models
"""
from app.services.accounts import reset_all_model_configs


if __name__ == '__main__':
    count = reset_all_model_configs()
    print(f'Reset {count} account configurations to the fixed DeepSeek preset.')
