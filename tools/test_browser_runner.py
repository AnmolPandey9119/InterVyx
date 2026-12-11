#!/usr/bin/env python3
"""Real-browser test of the in-browser C / C++ / Java Run (js/native-runner.js).

    pip install playwright && playwright install chromium     # once
    python tools/test_browser_runner.py

Downloads the three npm packages into a temp folder (needs npm + internet), serves your repo's js/
folder plus those packages from a tiny local web server, opens headless Chromium and runs ~25 programs
(C, C++, Java: correct output, compile errors, crashes, infinite loops, fall-back cases).
Prints PASS/FAIL per program; exit code 1 if anything fails.
"""
import functools, http.server, json, os, socketserver, subprocess, sys, tempfile, threading, time
from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CLANG, JAVA, WASI = "22.0.0-git20695-13", "0.1.0", "0.4.2"

C_SUM = '#include <stdio.h>\nint main(){int a,b;scanf("%d %d",&a,&b);printf("%d\\n",a+b);return 0;}'
JM = lambda body: "import java.util.*;\nimport java.io.*;\npublic class Main {\n" + body + "\n}"
CASES = [
    ("C sum", "c", C_SUM, "3 4\n", 3000, ("out", "7")),
    ("C compile error", "c", "int main( { return 0; }", "", 3000, ("compile_error",)),
    ("C division by zero", "c", '#include <stdio.h>\nint main(){int a;scanf("%d",&a);printf("%d\\n",10/a);}', "0\n", 3000, ("runtime_error",)),
    ("C infinite loop", "c", "int main(){volatile int x=0; while(1){x++;} }", "", 1500, ("timeout",)),
    ("C deep recursion", "c", '#include <stdio.h>\nint f(int n){return n==0?0:1+f(n-1);}\nint main(){printf("%d\\n",f(200000));}', "", 3000, ("out", "200000")),
    ("C 40 MB global array", "c", '#include <stdio.h>\nstatic int a[10000000];\nint main(){a[9999999]=5;printf("%d\\n",a[9999999]);}', "", 3000, ("out", "5")),
    ("C++ STL", "cpp", '#include <iostream>\n#include <vector>\n#include <algorithm>\nint main(){int n;std::cin>>n;std::vector<int>v(n);for(auto&x:v)std::cin>>x;std::sort(v.begin(),v.end());for(int x:v)std::cout<<x<<" ";std::cout<<"\\n";}', "5\n5 3 1 4 2\n", 3000, ("out", "1 2 3 4 5")),
    ("C++ bits/stdc++.h", "cpp", '#include <bits/stdc++.h>\nusing namespace std;\nint main(){map<string,int>m;m["a"]++;m["a"]++;priority_queue<int>pq;pq.push(3);pq.push(9);cout<<m["a"]<<" "<<pq.top()<<endl;}', "", 3000, ("out", "2 9")),
    ("C++ try/catch -> server", "cpp", "#include <iostream>\nint main(){try{throw 1;}catch(int e){std::cout<<e;}}", "", 3000, ("fallback",)),
    ("C++ compile error", "cpp", "#include <iostream>\nint main(){ std::cout << x; }", "", 3000, ("compile_error",)),
    ("Java Scanner", "java", "import java.util.*;\npublic class Main { public static void main(String[] x){ Scanner s=new Scanner(System.in); System.out.println(s.nextInt()+s.nextInt()); } }", "3 4\n", 6000, ("out", "7")),
    ("Java collections", "java", JM('public static void main(String[] a) throws IOException { BufferedReader br=new BufferedReader(new InputStreamReader(System.in)); int n=Integer.parseInt(br.readLine().trim()); List<Integer> l=new ArrayList<>(); StringTokenizer st=new StringTokenizer(br.readLine()); for(int i=0;i<n;i++) l.add(Integer.parseInt(st.nextToken())); Collections.sort(l); System.out.println(l); }'), "3\n3 1 2\n", 6000, ("out", "[1, 2, 3]")),
    ("Java compile error", "java", JM('public static void main(String[] a){ int x = "s"; }'), "", 6000, ("compile_error",)),
    ("Java exception", "java", JM("public static void main(String[] a){ int[] z=new int[2]; System.out.println(z[5]); }"), "", 6000, ("runtime_error",)),
    ("Java System.exit -> server", "java", JM('public static void main(String[] a){ System.exit(3); }'), "", 6000, ("fallback",)),
    ("Java infinite loop", "java", JM("public static void main(String[] a){ long x=0; while(true){x++;} }"), "", 2000, ("timeout",)),
    ("Java works after timeout", "java", JM('public static void main(String[] a){ System.out.println("alive"); }'), "", 6000, ("out", "alive")),
]


def main():
    tmp = tempfile.mkdtemp()
    subprocess.check_call(["npm", "init", "-y"], cwd=tmp, stdout=subprocess.DEVNULL)
    subprocess.check_call(["npm", "install", f"@yowasp/clang@{CLANG}", f"@live-codes/java-wasm@{JAVA}", f"@bjorn3/browser_wasi_shim@{WASI}"], cwd=tmp, stdout=subprocess.DEVNULL)
    srv = os.path.join(tmp, "srv")
    npmdir = os.path.join(srv, "vendor", "npm")
    for scope, name, ver in [("@yowasp", "clang", CLANG), ("@live-codes", "java-wasm", JAVA), ("@bjorn3", "browser_wasi_shim", WASI)]:
        os.makedirs(os.path.join(npmdir, scope), exist_ok=True)
        os.symlink(os.path.join(tmp, "node_modules", scope, name), os.path.join(npmdir, scope, f"{name}@{ver}"))
    os.symlink(os.path.join(ROOT, "js"), os.path.join(srv, "js"))
    open(os.path.join(srv, "t.html"), "w").write("<script>window.INTERVYX_TOOLCHAIN_SOURCES=['/vendor/npm'];</script><script src='/js/code-runner.js'></script>")

    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    H.extensions_map[".wasm"] = "application/wasm"
    H.extensions_map[".js"] = "text/javascript"
    socketserver.TCPServer.allow_reuse_address = True
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(H, directory=srv))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    bad = 0
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.goto(f"http://127.0.0.1:{port}/t.html")
        for name, lang, src, stdin, timeout, want in CASES:
            t0 = time.time()
            res = page.evaluate("""async ([lang, src, stdin, timeout]) => { try { return {ok: true, r: await HVCodeRunner.run(lang, src, stdin, timeout)}; }
              catch (e) { return {ok: false, fb: !!e.fallbackToServer, ce: !!e.compileError, m: String(e.message)}; } }""", [lang, src, stdin, timeout])
            kind = want[0]
            ok = ((kind == "out" and res["ok"] and res["r"]["output"].strip() == want[1])
                  or (kind == "compile_error" and not res["ok"] and res["ce"] and not res["fb"])
                  or (kind == "fallback" and not res["ok"] and res["fb"])
                  or (kind == "timeout" and res["ok"] and res["r"]["timed_out"])
                  or (kind == "runtime_error" and res["ok"] and res["r"]["error"] and not res["r"]["timed_out"]))
            bad += 0 if ok else 1
            print(f"{'PASS' if ok else 'FAIL'}  {name:<28} {time.time() - t0:5.1f}s")
        b.close()
    print("ALL PASSED" if not bad else f"{bad} FAILED")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()