"""Set, show or remove this user's nightly measurement."""
import argparse, json, os, plistlib, re, shlex, shutil, subprocess as sp, sys, tempfile
from pathlib import Path
from xml.sax.saxutils import escape

NAME = "edge-llm-bench.night"
NIGHT = Path(__file__).resolve().with_name("night.py")
FAULTS = NIGHT.parents[2]/"mine/logs/clock.txt"       # what stops it before it has a log of its own

def run(*cmd, check=True, data=None):
    p = sp.run(cmd, input=data, capture_output=True)
    if check and p.returncode:
        raise ValueError((p.stderr or p.stdout).decode(errors="replace").strip() or f"{cmd[0]} failed")
    return p

WORK = r"[/\\]next[/\\]tools[/\\]night\.py"
SERVICE = r"\[Service\]\nType=oneshot\nExecStart=.*"+WORK+".*\n"
TIMER = r"\[Timer\]\nOnCalendar=\*-\*-\* \d\d:\d\d:00\n\[Install\]\nWantedBy=timers\.target\n"

def own(true, what):
    """Another program or a person can use the same name. Only what this file wrote is replaced or removed."""
    if not true: raise ValueError(f"{what} was not written by clock.py and stays as it is")

def unit(path, form):
    if path.is_symlink() or path.exists():
        own(not path.is_symlink() and path.is_file() and re.fullmatch(form,path.read_text(encoding="utf-8",errors="replace")),path)

def agent(path):
    try: doc = plistlib.loads(path.read_bytes())
    except Exception: return False
    return (not path.is_symlink() and set(doc)=={"Label","ProgramArguments","StandardErrorPath","StartCalendarInterval"}
            and any(re.search(WORK+"$",str(s)) for s in doc["ProgramArguments"]))

def cron(action, at, cmd):
    mark = b" # " + NAME.encode()
    p = run("crontab", "-l", check=False)
    if p.returncode and action!="on" and b"not allowed" in p.stderr.lower(): return
    if p.returncode and b"no crontab" not in p.stderr.lower():
        raise ValueError("Cannot read crontab. Check crontab -l")
    lines = p.stdout.splitlines(keepends=True)
    ours = [x for x in lines if x.rstrip().endswith(mark) and re.search(WORK.encode(),x)]
    if action=="show": return b"".join(ours).decode()
    kept = b"".join(x for x in lines if x not in ours)
    if action=="on":
        h,m = map(int,at.split(":"))
        words,faults = (s.replace("%",r"\%") for s in (shlex.join(cmd),shlex.quote(str(FAULTS))))
        if kept and not kept.endswith(b"\n"): kept += b"\n"
        kept += f"{m} {h} * * * {words} >/dev/null 2>>{faults}".encode()+mark+b"\n"
    if kept!=p.stdout: run("crontab","-",data=kept)

def change(action,at,cmd):
    home = Path.home()
    if action=="on": FAULTS.parent.mkdir(parents=True,exist_ok=True)
    if sys.platform=="win32":
        if action!="show":
            p = run("schtasks","/Query","/TN",NAME,"/XML",check=False)
            own(p.returncode or re.search(WORK.encode(),p.stdout.replace(b"\0",b"")),"The task "+NAME)
        if action=="on":
            # /TR is too short for two full paths and the weekly options.
            # The names in the environment can be wrong, over ssh they are. The number of the account is not.
            user = run("whoami","/user","/fo","csv","/nh").stdout.decode("ascii","replace").split('"')[-2]
            xml = f"""<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<Triggers><CalendarTrigger><StartBoundary>2000-01-01T{at}:00</StartBoundary>
<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger></Triggers>
<Principals><Principal id="me"><UserId>{escape(user)}</UserId><LogonType>LOGON</LogonType>
<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
<Actions Context="me"><Exec><Command>{escape(cmd[0])}</Command>
<Arguments>{escape(sp.list2cmdline(cmd[1:]))}</Arguments></Exec></Actions></Task>"""
            with tempfile.TemporaryDirectory() as temp:
                file = Path(temp)/"night.xml"
                # S4U starts with nobody signed in too, such as after a restart at night. Only an administrator may ask for it.
                for logon in "S4U","InteractiveToken":
                    file.write_text(xml.replace("LOGON",logon),encoding="utf-16")
                    made = run("schtasks","/Create","/TN",NAME,"/XML",file,"/F",check=logon!="S4U")
                    if not made.returncode: break
            if logon!="S4U": return "It starts only while you are signed in. As an administrator, clock.py on can change that."
        else:
            p = run("schtasks","/Query","/TN",NAME,"/V","/FO","LIST",check=False)
            if p.returncode: return
            if action=="show": return p.stdout.decode(errors="replace")
            run("schtasks","/Delete","/TN",NAME,"/F")
    elif sys.platform=="darwin":
        file = home/"Library/LaunchAgents"/(NAME+".plist")
        domain = f"gui/{os.getuid()}"
        if action=="show": return file.read_text(encoding="utf-8") if file.exists() else None
        if file.is_symlink() or file.exists(): own(agent(file),file)
        # It can still be loaded after its file has gone.
        p = run("launchctl","print",domain+"/"+NAME,check=False)
        own(p.returncode or re.search(WORK.encode(),p.stdout),"The loaded agent "+NAME)
        if not p.returncode:
            run("launchctl","bootout",domain+"/"+NAME)
        file.unlink(missing_ok=True)
        if action=="on":
            h,m = map(int,at.split(":"))
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(plistlib.dumps(dict(Label=NAME,ProgramArguments=cmd,StandardErrorPath=str(FAULTS),
                                           StartCalendarInterval=dict(Hour=h,Minute=m))))
            run("launchctl","bootstrap",domain,file)
            return "It starts only while you are signed in. After a restart, sign in once."
    else:
        folder = Path(os.getenv("XDG_CONFIG_HOME") or home/".config")/"systemd/user"
        service,timer = (folder/(NAME+"."+s) for s in ("service","timer"))
        system = "systemctl","--user"
        if not (shutil.which("systemctl") and not run(*system,"show-environment",check=False).returncode):
            if timer.exists(): raise ValueError("Start the systemd user manager and try again")
            return cron(action,at,cmd)
        if action=="show":
            if timer.exists(): return timer.read_text(encoding="utf-8")+service.read_text(encoding="utf-8")
            return cron(action,at,cmd) if shutil.which("crontab") else None
        unit(service,SERVICE); unit(timer,TIMER)
        if shutil.which("crontab"): cron("off",at,cmd)
        if action=="off":
            if not (timer.exists() or service.exists()): return
            if timer.exists(): run(*system,"disable","--now",timer.name)
            for path in (timer,service): path.unlink(missing_ok=True)
        else:
            folder.mkdir(parents=True,exist_ok=True)
            words = " ".join(json.dumps(s,ensure_ascii=False) for s in cmd).replace("%","%%").replace("$","$$")
            for path,text in ((service,f"[Service]\nType=oneshot\nExecStart={words}\n"),
                              (timer,f"[Timer]\nOnCalendar=*-*-* {at}:00\n[Install]\nWantedBy=timers.target\n")):
                data = text.encode()      # a name that is not UTF-8 stops here, before the file is there
                path.write_bytes(data)
        run(*system,"daemon-reload")
        if action=="on":
            run(*system,"enable","--now",timer.name)
            if shutil.which("loginctl") and run("loginctl","show-user",str(os.getuid()),"-p","Linger",check=False).stdout.strip()==b"Linger=no":
                return "It starts only while you are signed in. loginctl enable-linger changes that."

def settings():
    """Where files and compilers lie and how much disk stays free are as in the shell that set the clock. A token is never written down."""
    for key in ("BENCH_CACHE","BENCH_MINE","HF_HOME","ANDROID_NDK_HOME","BENCH_KEEP_FREE","BENCH_KEEP_FILES","BENCH_SWIFT_RESOLVE","BENCH_IOS_SIGNING","BENCH_IOS_APPS"):
        if value := os.environ.get(key):
            yield from ("--set",f"{key}={value if key in ('BENCH_KEEP_FREE','BENCH_KEEP_FILES','BENCH_SWIFT_RESOLVE') else Path(value).expanduser().absolute()}")

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,allow_abbrev=False,
        usage="%(prog)s on --at HH:MM --until HH:MM [--send] [--make-room-on-iphone] [--wait-with COMMAND] [-- week options] | off | show")
    p.add_argument("action",choices=("on","off","show"))
    a,args = p.parse_known_args(argv)
    cmd,at = [sys.executable,str(NIGHT),*args],None
    if a.action=="on":
        if __package__: from .night import options
        else: from night import options
        at = options(args,clock=True)[0].at
        cmd[2:2] = settings()
        # A clock starts with a bare PATH: git, pip and the compilers are found where they are found now.
        if sys.platform!="win32": cmd[:0] = ["/usr/bin/env","PATH="+os.environ["PATH"]]
        if any("\n" in s or "\r" in s for s in cmd): p.error("Keep each option on one line")
    elif args: p.error("Give options only with on")
    try:
        shown = change(a.action,at,cmd)
        if a.action=="show": print((shown or "Off. Use clock.py on to start.").strip())
        else: print("Off." if a.action=="off" else f"Daily at {at}. See mine/logs.",*([shown] if shown else []))
    except (OSError,ValueError) as exc:
        print(f"{exc}. Check the user schedule and retry.",file=sys.stderr)
        return 1
    return 0

if __name__=="__main__": sys.exit(main())
