"""Run the local single-operator workspace on the registered callback port."""
if __name__ == '__main__':
    import uvicorn
    uvicorn.run('app.main:create_app', factory=True, host='127.0.0.1', port=3000,
                access_log=False)
