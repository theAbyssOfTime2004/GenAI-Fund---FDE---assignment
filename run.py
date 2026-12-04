"""Start the outreach workspace.

Local (default): http://127.0.0.1:3000, the callback port registered with X.
Hosted: set HOST=0.0.0.0 behind an HTTPS proxy such as Caddy (see DEPLOY.md).
"""
import os

if __name__ == '__main__':
    import uvicorn
    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT', '3000'))
    # Trust X-Forwarded-Proto/For only from the local reverse proxy.
    uvicorn.run('app.main:create_app', factory=True, host=host, port=port, access_log=False,
                proxy_headers=True, forwarded_allow_ips=os.environ.get('FORWARDED_ALLOW_IPS', '127.0.0.1'))
