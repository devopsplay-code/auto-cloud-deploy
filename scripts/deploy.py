#!/usr/bin/env python3
"""
Robust deploy script:
- Safe terraform output parsing (JSON + fallbacks)
- Retries for transient output issues
- Finds SSH key automatically
- Handles setup.sh path correctly (both local + CI)
- Uses rsync (or scp fallback) for /var/www/html
- Fixes SSH key permissions automatically (chmod 600)
"""
import subprocess
import json
import time
import os
import sys
import shutil
import re

# ---------------------------
# Config (auto-detect paths)
# ---------------------------
base_dir = os.getcwd()
terraform_dir = "../terraform" if os.path.basename(base_dir) == "scripts" else "terraform"
app_dir = "../app" if os.path.basename(base_dir) == "scripts" else "app"
setup_script_local = "setup.sh"
setup_script = (
    setup_script_local
    if os.path.exists(setup_script_local)
    else os.path.join("scripts", "setup.sh")
)
user = os.environ.get("SSH_USER", "ubuntu")
remote_path = os.environ.get("REMOTE_PATH", "/var/www/html/")

# Candidate key locations
key_candidates = [
    "../aws_auto.pem",
    "aws_auto.pem",
    os.path.expanduser("~/.ssh/aws_auto.pem"),
    os.path.expanduser("~/.ssh/id_rsa"),
]

# ---------------------------
# Helpers
# ---------------------------
def die(msg, code=1):
    print("❌", msg)
    sys.exit(code)

def run_cmd(cmd, cwd=None, check=True):
    print("▶️  Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        print("--- STDOUT ---")
        print(proc.stdout.strip())
        print("---- STDERR ----")
        print(proc.stderr.strip())
        if check:
            die(f"Command failed: {' '.join(cmd)} (exit {proc.returncode})")
    return proc.stdout

def find_ssh_key():
    for p in key_candidates:
        p_exp = os.path.expanduser(p)
        if os.path.exists(p_exp):
            return os.path.abspath(p_exp)
    return None

def try_parse_json_output(raw):
    if not raw:
        raise ValueError("empty output")
    s = raw.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end != -1 and end > start:
            snippet = s[start:end+1]
            return json.loads(snippet)
        raise

def is_valid_ipv4(ip):
    try:
        return bool(re.match(r"^(?:\d{1,3}\.){3}\d{1,3}$", ip))
    except:
        return False

def extract_ip_from_plain_output(text):
    for pattern in [
        r'instance_public_ip\s*=\s*"?([\d\.]+)"?',
        r'(public_ip|instance_ip|public_ip_address)\s*=\s*"?([\d\.]+)"?',
        r'(\d{1,3}(?:\.\d{1,3}){3})',
    ]:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    return None

# ---------------------------
# MAIN
# ---------------------------
def main():
    # 🔑 Find SSH key
    key_path = find_ssh_key()
    if not key_path:
        die(f"SSH key not found. Checked: {', '.join(key_candidates)}")
    print(f"🔑 Using SSH key: {key_path}")

    # 🔒 Fix permissions (chmod 600)
    if os.name != "nt":  # skip Windows
        print(f"🔒 Setting secure permissions for SSH key...")
        os.chmod(key_path, 0o600)

    print(f"📄 Using setup script: {setup_script}")

    # 1️⃣ Terraform init + apply
    print("🚀 Running Terraform...")
    run_cmd(["terraform", "init"], cwd=terraform_dir)
    run_cmd(["terraform", "apply", "-auto-approve"], cwd=terraform_dir)

    # 2️⃣ Fetch EC2 IP (retry)
    print("🔍 Fetching EC2 Public IP...")
    ec2_ip = None
    for attempt in range(1, 6):
        print(f"ℹ️  Attempt {attempt}/6 to read terraform outputs...")
        out = run_cmd(["terraform", "output", "-json"], cwd=terraform_dir, check=False)
        try:
            data = try_parse_json_output(out)
            for key in ["instance_public_ip", "public_ip", "instance_ip", "public_ip_address"]:
                if key in data:
                    ec2_ip = str(data[key].get("value"))
                    break
        except Exception:
            plain = run_cmd(["terraform", "output"], cwd=terraform_dir, check=False)
            ec2_ip = extract_ip_from_plain_output(plain)

        if ec2_ip and is_valid_ipv4(ec2_ip):
            print(f"✅ EC2 Instance IP: {ec2_ip}")
            break
        print("⚠️ IP not found yet, retrying in 4s...")
        time.sleep(4)

    if not ec2_ip:
        die("Failed to fetch EC2 IP from Terraform outputs")

    # 3️⃣ Wait for EC2 to boot
    print("🕐 Waiting 30 seconds for EC2 to boot up...")
    time.sleep(30)

    # 4️⃣ Upload + run setup.sh
    if not os.path.exists(setup_script):
        die(f"{setup_script} not found in {os.getcwd()} — make sure it's committed.")
    ssh_opts = ["-o", "UserKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=no"]
    run_cmd(["scp"] + ssh_opts + ["-i", key_path, setup_script, f"{user}@{ec2_ip}:/home/{user}/"])
    run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", f"bash /home/{user}/setup.sh"])
    print("🎉 EC2 setup complete!")

    # 5️⃣ Build React app
    print("⚡ Building React app...")
    if not os.path.isdir(app_dir):
        die(f"App directory '{app_dir}' not found.")
    if not os.path.exists(os.path.join(app_dir, "package.json")):
        die(f"package.json not found in {app_dir}.")
    run_cmd(["npm", "install"], cwd=app_dir)
    run_cmd(["npm", "run", "build"], cwd=app_dir)
    build_dir = os.path.join(app_dir, "build")
    if not os.path.isdir(build_dir):
        die(f"Build directory missing at {build_dir}")

    # 6️⃣ Upload build to EC2
    print("📦 Uploading React build to EC2...")
    run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", f"sudo mkdir -p {remote_path} && sudo rm -rf {remote_path}*"])
    if shutil.which("rsync"):
        print("ℹ️ Using rsync to copy files...")
        run_cmd([
            "rsync", "-avz",
            "-e", f"ssh -o UserKnownHostsFile=/dev/null -o StrictHostKeyChecking=no -i {key_path}",
            "--rsync-path", "sudo rsync",
            f"{build_dir}/", f"{user}@{ec2_ip}:{remote_path}"
        ])
    else:
        print("⚠️ rsync not found. Falling back to scp...")
        run_cmd([
            "scp", "-r", "-o", "StrictHostKeyChecking=no",
            "-i", key_path, f"{build_dir}/.", f"{user}@{ec2_ip}:{remote_path}"
        ])

    print("🚀✅ React app deployed successfully!")
    print(f"🌐 Access your web server at: http://{ec2_ip}")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        die("Interrupted by user", code=130)
