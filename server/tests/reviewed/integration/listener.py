from contextlib import contextmanager
import time, socket, uvicorn, threading
@contextmanager
def app_listener(app):
    # Pass prebound port to uvicorn; no non-loopback bind or private network.
    sock = socket.socket()
    sock.bind(("127.0.0.1",0))
    port=sock.getsockname()[1]
    uv=uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    th=threading.Thread(target=lambda:uv.run(sockets=[sock]),daemon=True); th.start()
    try:
        for _ in range(200):
            if uv.started:break
            time.sleep(.01)
        assert uv.started
        yield f"http://127.0.0.1:{port}"
    finally:
        uv.should_exit=True; th.join(5); sock.close()

@contextmanager
def core_listener(app):
    import multiprocessing
    sock=socket.socket()
    sock.bind(('127.0.0.1',0));sock.listen()
    uv=uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off'))
    proc=multiprocessing.get_context('fork').Process(target=uv.run,kwargs={'sockets':[sock]});proc.start()
    try:yield 'http://127.0.0.1:'+str(sock.getsockname()[1])
    finally:proc.terminate();proc.join(5);sock.close()
