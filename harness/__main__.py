"""python -m harness [--host H] [--port P] [--no-browser]"""
import argparse
import atexit
import os
import sys
import threading
import webbrowser

from . import __version__
from .ollama import OllamaError
from .server import make_server


def main():
    ap = argparse.ArgumentParser(description="Harness: agente de código local com Ollama ou servidor compatível com OpenAI")
    ap.add_argument("--host", default=os.environ.get("HARNESS_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("HARNESS_PORT", "8765")))
    ap.add_argument("--no-browser", action="store_true", help="não abrir o navegador")
    args = ap.parse_args()

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("\n  ATENÇÃO: a interface vai ficar acessível na rede, SEM senha, e o agente roda comandos\n"
              "  nesta máquina. Só faça isso numa rede em que você confia.\n")
        os.environ.setdefault("HARNESS_ALLOW_REMOTE", "1")

    try:
        server, app = make_server(args.host, args.port)
    except OSError as e:
        print(f"Não consegui abrir a porta {args.port}: {e}\nTente: --port {args.port + 1}")
        sys.exit(1)
    atexit.register(app.processes.kill_all)
    atexit.register(app.local.stop)
    if app.imported:
        print(f"  {len(app.imported)} conversa(s) do harness antigo importada(s) (a pasta sessions/ original não foi alterada)")

    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    print(f"Harness {__version__}")
    if app.settings["backend"] == "local":
        from .hardware import summary
        app.pick_default_model()
        print(f"  Máquina: {summary(app.local.hardware())}")
        print(f"  llama.cpp: {app.local.llama_server() or 'não instalado (a interface instala)'}")
        print(f"  Modelo: {app.settings['local_model'] or '(nenhum baixado: abra Modelos na interface)'}")
    else:
        try:
            client = app.ollama()
            v = client.version()
            print(f"  {client.name} ({v}) em {getattr(client, 'base', app.settings['ollama_url'])}")
            app.pick_default_model()
            print(f"  Modelo: {app.settings['model'] or '(nenhum instalado — rode: ollama pull <modelo>)'}")
        except OllamaError as e:
            print(f"  AVISO: {e}\n  Inicie o Ollama (ollama serve) ou o seu servidor, ou ajuste a URL em Configurações.")
    print(f"  Interface: {url}\n  Ctrl+C para sair.")
    app.compact_on_start()

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nencerrando…")
    finally:
        app.processes.kill_all()
        app.local.stop()
        server.server_close()


if __name__ == "__main__":
    main()
