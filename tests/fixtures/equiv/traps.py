import os, pickle, subprocess, hashlib, yaml
from flask import request, redirect


class Base:
    def run(self, cmd):
        return os.system(cmd)  # eval( in comment: eval("x")


class Child(Base):
    API_KEY = "sk_live_abcdef1234567890"

    def go(self):
        s = "eval(user) and os.system('x')"
        t = '''multi
        exec(line) pickle.loads(z)
        '''
        q = f"SELECT * FROM t WHERE id={self.x}"
        return self.run(s + t + q)

    async def agen(self, name):
        cur.execute("SELECT * FROM u WHERE n='" + name + "'")
        cur.execute("SELECT 1")
        return hashlib.md5(name.encode()).hexdigest()


def handler():
    target = request.args.get("next")
    subprocess.run("ls " + target, shell=True)
    yaml.load(open("c.yml"))
    data = pickle.loads(request.data)
    return redirect(target)


def outer():
    def inner(x):
        return eval(x)
    h = lambda y: exec(y)
    return inner, h


def safe():
    return subprocess.run(["ls"], shell=False), open("fixed.txt")

password = "hunter2hunter2"
