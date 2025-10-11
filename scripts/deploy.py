#!/usr/bin/env python3
"""
Robust deploy script:
- safe terraform output parsing (JSON + fallbacks)
- retries for transient output issues
- finds SSH key from common locations
- uses rsync (or scp fallback) and handles remote sudo for /var/www/html
- clear logs and early exits with helpful messages
"""
import subprocess
import json
import time
import os
import sys
import shutil
import re

# ---------------------------
# Config (adjust if needed)
# ---------------------------
terraform_dir = os.environ.get("TERRAFORM_DIR",
                               "../terraform" if os.path.basename(os.getcwd()) == "scripts" else "terraform")
app_dir = os.environ.get("APP_DIR",
                         "../app" if os.path.basename(os.getcwd()) == "scripts" else "app")
setup_script = "setup.sh"
user = os.environ.get("SSH_USER", "ubuntu")
remote_path = os.environ.get("REMOTE_PATH", "/var/www/html/")

# Candidate key locations (in order)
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
    """Run a command and return stdout (text). Exits on error when check=True."""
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
        if not p:
            continue
        p_exp = os.path.expanduser(p)
        if os.path.exists(p_exp):
            return os.path.abspath(p_exp)
    return None

def try_parse_json_output(raw):
    """Try json.loads(raw) and fallback to extracting first {...}..."""
    if not raw:
        raise ValueError("empty output")
    s = raw.strip()
    # first try direct
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # try extract first { ... } block (useful if extra text surrounds JSON)
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end != -1 and end > start:
            snippet = s[start:end+1]
            return json.loads(snippet)  # may raise
        raise

def is_valid_ipv4(ip):
    if not isinstance(ip, str):
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False

def extract_ip_from_plain_output(text):
    """Try to find a dotted IPv4 address from terraform plain output"""
    # look for common patterns like: instance_public_ip = "1.2.3.4"
    m = re.search(r'instance_public_ip\s*=\s*"?([\d\.]+)"?', text)
    if m:
        return m.group(1)
    # other common keys
    m = re.search(r'(public_ip|instance_ip|public_ip_address)\s*=\s*"?([\d\.]+)"?', text)
    if m:
        return m.group(2)
    # fallback: any IPv4 in text
    m = re.search(r'(\d{1,3}(?:\.\d{1,3}){3})', text)
    if m:
        return m.group(1)
    return None

# ---------------------------
# MAIN
# ---------------------------
def main():
    # find ssh key
    key_path = find_ssh_key()
    if not key_path:
        die(f"SSH key not found. Checked: {', '.join(key_candidates)}")
    print(f"🔑 Using SSH key: {key_path}")

    # 1) terraform init & apply
    print("🚀 Running Terraform...")
    run_cmd(["terraform", "init"], cwd=terraform_dir)
    run_cmd(["terraform", "apply", "-auto-approve"], cwd=terraform_dir)

    # 2) fetch EC2 public IP robustly (retries)
    print("🔍 Fetching EC2 Public IP...")
    ec2_ip = None
    attempts = 6
    for attempt in range(1, attempts + 1):
        print(f"ℹ️  Attempt {attempt}/{attempts} to read terraform outputs...")
        out = run_cmd(["terraform", "output", "-json"], cwd=terraform_dir, check=False)
        # try JSON parse
        try:
            data = try_parse_json_output(out)
            # look for common output keys
            possible_keys = ["instance_public_ip", "public_ip", "instance_ip", "public_ip_address", "ec2_public_ip"]
            for key in possible_keys:
                if key in data:
                    val = data[key].get("value")
                    if isinstance(val, (list, tuple)) and val:
                        val = val[0]
                    if val:
                        ec2_ip = str(val)
                        break
            # if not found, try to take first output value
            if ec2_ip is None and isinstance(data, dict) and len(data) > 0:
                first = next(iter(data.values()))
                val = first.get("value")
                if isinstance(val, (list, tuple)) and val:
                    val = val[0]
                if val:
                    ec2_ip = str(val)
        except Exception:
            # fallback to plain `terraform output`
            plain = run_cmd(["terraform", "output"], cwd=terraform_dir, check=False)
            ip = extract_ip_from_plain_output(plain)
            if ip:
                ec2_ip = ip

        # validate ip
        if ec2_ip and is_valid_ipv4(ec2_ip):
            print(f"✅ EC2 Instance IP: {ec2_ip}")
            break

        # if not succeeded yet, wait and retry (but avoid long waits)
        sleep_for = 2 if attempt < 4 else 4
        print(f"⚠️ Could not parse IP yet (raw first 200 chars): {out.strip()[:200]!r}")
        if attempt < attempts:
            print(f"⏳ Retrying in {sleep_for}s...")
            time.sleep(sleep_for)
        else:
            print("⛔ All attempts exhausted. Final raw terraform -json output:")
            print(out)
            plain = run_cmd(["terraform", "output"], cwd=terraform_dir, check=False)
            print("\n--- terraform output (plain) ---")
            print(plain)
            die("Failed to obtain a valid EC2 IPv4 address from Terraform outputs.")

    # 3) wait for EC2 to be ready
    print("🕐 Waiting 30 seconds for EC2 to boot up...")
    time.sleep(30)

    # 4) upload & run setup.sh
    if not os.path.exists(setup_script):
        die(f"{setup_script} not found in current working dir ({os.getcwd()}). Make sure it's present.")
    ssh_opts = ["-o", "UserKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=no"]
    scp_cmd = ["scp"] + ssh_opts + ["-i", key_path, setup_script, f"{user}@{ec2_ip}:/home/{user}/"]
    run_cmd(scp_cmd)
    run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", "bash /home/{}/{}".format(user, setup_script)])

    print("🎉 EC2 setup complete!")

    # 5) build react app
    print("⚡ Building React app...")
    if not os.path.isdir(app_dir):
        die(f"App directory '{app_dir}' not found.")
    if not os.path.exists(os.path.join(app_dir, "package.json")):
        die(f"package.json not found in {app_dir}. Are you in the right folder?")
    run_cmd(["npm", "install"], cwd=app_dir)
    run_cmd(["npm", "run", "build"], cwd=app_dir)
    build_dir = os.path.join(app_dir, "build")
    if not os.path.isdir(build_dir):
        die(f"Build directory not found at {build_dir} (npm build may have failed).")

    # 6) upload build to EC2 (use rsync with sudo where possible)
    print("📦 Uploading React build to EC2...")

    # ensure remote path exists and clear old content
    run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", f"sudo mkdir -p {remote_path} && sudo rm -rf {remote_path}*"])

    if shutil.which("rsync"):
        print("ℹ️ Using rsync (recommended) to copy files with remote sudo.")
        rsync_cmd = [
            "rsync", "-avz",
            "-e", f"ssh -o UserKnownHostsFile=/dev/null -o StrictHostKeyChecking=no -i {key_path}",
            "--rsync-path", "sudo rsync",
            f"{build_dir}/", f"{user}@{ec2_ip}:{remote_path}"
        ]
        run_cmd(rsync_cmd)
    else:
        print("⚠️ rsync not found locally. Falling back to scp + sudo move on remote.")
        timestamped = f"/home/{user}/build_upload_{int(time.time())}"
        run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", f"mkdir -p {timestamped}"])
        run_cmd(["scp"] + ssh_opts + ["-i", key_path, "-r", f"{build_dir}/.", f"{user}@{ec2_ip}:{timestamped}/"])
        run_cmd(["ssh"] + ssh_opts + ["-i", key_path, f"{user}@{ec2_ip}", f"sudo rm -rf {remote_path}* && sudo mv {timestamped}/* {remote_path} && sudo rm -rf {timestamped}"])

    print("🚀✅ React app deployed successfully!")
    print(f"🌐 Access your web server at: http://{ec2_ip}")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        die("Interrupted by user", code=130)
