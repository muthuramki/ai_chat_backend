import requests, json, os

url = os.getenv('API_URL', 'http://127.0.0.1:8000/ai')
headers = {
    'Content-Type': 'application/json',
    'X-Connection-ID': '2'
}
payload = {
    'prompt': 'Show all users',
    'history': [],
    'confirm': False
}
resp = requests.post(url, json=payload, headers=headers)
print('Status:', resp.status_code)
print('Response:', resp.json())
