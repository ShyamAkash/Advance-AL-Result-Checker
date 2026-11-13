"""Local preview launcher accepting the preview host and port arguments."""
import argparse
import uvicorn
parser = argparse.ArgumentParser()
parser.add_argument('--host', default='127.0.0.1')
parser.add_argument('--port', type=int, default=8000)
parser.add_argument('--strictPort', action='store_true')
args = parser.parse_args()
uvicorn.run('app:app', host=args.host, port=args.port)
