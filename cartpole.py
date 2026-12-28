"""Optional online example. One persistent SBCL process performs evolution."""
import argparse
import subprocess

import gymnasium as gym
from demo import ROOT, SBCL


def train(env, seed, generations, population, episodes):
    cmd = SBCL + [str(ROOT / "examples/online.lisp"), str(seed), str(generations),
                  str(population), str(env.observation_space.shape[0]), str(env.action_space.n)]
    reports = 0
    with subprocess.Popen(cmd, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            for line in proc.stdout:
                op, *v = line.split()
                if op == "GEN":
                    reports += 1
                    print(f"Generation {v[0]} | best {v[1]} | mean {v[2]} | teams {v[3]}", flush=True)
                    continue
                if op != "BEGIN":
                    raise RuntimeError(line)
                total = 0.0
                for episode in range(episodes):
                    # All roots in a generation face identical initial states.
                    obs, _ = env.reset(seed=seed + (int(v[0])-1)*episodes + episode)
                    while True:
                        print(*map(float, obs), file=proc.stdin, flush=True)
                        tag, value = proc.stdout.readline().split()
                        if tag != "ACT" or not env.action_space.contains(int(value)):
                            raise ValueError(f"Unexpected response {tag} {value}")
                        obs, reward, done, truncated, _ = env.step(int(value))
                        total += reward
                        if done or truncated:
                            break
                print("END", total / episodes, file=proc.stdin, flush=True)
            if proc.wait() or reports != generations:
                raise RuntimeError("Training did not finish")
        finally:
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--generations", type=int, default=10)
    p.add_argument("--population", type=int, default=24)
    p.add_argument("--episodes", type=int, default=2)
    args = p.parse_args()
    if args.episodes < 1 or args.generations < 1 or args.population < 4 or not 0 <= args.seed < 2**32:
        p.error("Use a uint32 seed, population >= 4 and positive episode and generation counts.")
    with gym.make("CartPole-v1") as env:
        train(env, **vars(args))
