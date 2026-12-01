"""Simulador de master WYES IoT SSR para testes e treinamento.

Exemplos:
    python ferramentas\\simulador.py                      (12 slaves, Modbus TCP, porta 15020)
    python ferramentas\\simulador.py --slaves 40 --porta 1502
    python ferramentas\\simulador.py --rtu --porta 4001    (imita ezTCP em modo transparente)

Depois cadastre no app um master com IP 127.0.0.1 e a porta escolhida.
Comandos no console: 'off N' / 'on N' (silencia/volta o slave N), 'quente N', 'sair'.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from predicteye.device.simulator import WyesSimulator  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Simulador de master WYES IoT SSR")
    ap.add_argument("--porta", type=int, default=15020)
    ap.add_argument("--slaves", type=int, default=12)
    ap.add_argument("--rtu", action="store_true", help="Modbus RTU sobre TCP em vez de Modbus TCP")
    ap.add_argument("--ip", default="127.0.0.1", help="use 0.0.0.0 para aceitar conexões de outros PCs")
    args = ap.parse_args()
    sim = WyesSimulator({n: 300 + 400 * (n % 7) for n in range(1, args.slaves + 1)}, host=args.ip, port=args.porta,
                        framing="rtu" if args.rtu else "tcp").start()
    print(f"Simulador rodando em {args.ip}:{sim.port} — {args.slaves} slaves — "
          f"{'RTU sobre TCP' if args.rtu else 'Modbus TCP'}")
    print("Comandos: off N | on N | quente N | sair")
    try:
        while True:
            try:
                cmd = input("> ").strip().split()
            except EOFError:
                break
            if not cmd:
                continue
            if cmd[0] == "sair":
                break
            if len(cmd) == 2 and cmd[1].isdigit():
                n = int(cmd[1])
                if cmd[0] == "off":
                    sim.set_silent(n, True)
                    print(f"slave {n} não responde mais")
                elif cmd[0] == "on":
                    sim.set_silent(n, False)
                    print(f"slave {n} voltou")
                elif cmd[0] == "quente" and n in sim.slaves:
                    sim.slaves[n].overheat = True
                    print(f"slave {n} esquentando")
    except KeyboardInterrupt:
        pass
    sim.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
