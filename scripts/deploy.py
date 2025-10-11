import subprocess
import json
import time
import os
import sys

# -----------------------------------------------------------
# 🗂️ PATH SETUP
# -----------------------------------------------------------
terraform_dir = "../terraform" if os.path.basename(os.getcwd()) == "scripts" else "terraform"
app_dir = "../app" if os.path.basename(os.getcwd()) == "scripts" else "app"
key_path = "../aws_auto.pem" if os.path.basename(os.getcwd()) == "scripts" else "aws_auto.pem"
setup_script = "setup.sh"
user = "ubuntu"
remote_path = "/var/www/html/"

# -----------------------------------------------------------
# 🪄 HELPER FUNCTION
# -----------------------------------------------------------
def run_cmd(cmd, cwd=None, check=True):
    """Run a shell command safely with logs."""
    print(f"▶️  Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0 and check:
        print(f"❌ ERROR: {result.stderr.strip()}")
        sys.exit(result.returncode)
    return result.stdout.strip()

# -----------------------------------------------------------
# 1️⃣ TERRAFORM INIT & APPLY
# -----------------------------------------------------------
print("🚀 Running Terraform...")
run_cmd(["terraform", "init"], cwd=terraform_dir)
run_cmd(["terraform", "apply", "-auto-approve"], cwd=terraform_dir)

# -----------------------------------------------------------
# 2️⃣ FETCH EC2 PUBLIC IP SAFELY
# -----------------------------------------------------------
print("🔍 Fetching EC2 Public IP...")
try:
    output = run_cmd(["terraform", "output", "-json"], cwd=terraform_dir)
    data = json.loads(output)
    ec2_ip = data["instance_public_ip"]["value"]
    print(f"✅ EC2 Instance IP: {ec2_ip}")
except Exception as e:
    print("❌ Failed to fetch EC2 IP:", e)
    sys.exit(1)

# -----------------------------------------------------------
# 3️⃣ WAIT FOR EC2 TO BE READY
# -----------------------------------------------------------
print("🕐 Waiting 30 seconds for EC2 to boot up...")
time.sleep(30)

# -----------------------------------------------------------
# 4️⃣ UPLOAD & RUN setup.sh ON EC2
# -----------------------------------------------------------
print("💻 Uploading and running setup.sh on EC2...")
run_cmd([
    "scp", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, setup_script, f"{user}@{ec2_ip}:/home/ubuntu/"
])

run_cmd([
    "ssh", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, f"{user}@{ec2_ip}", "bash setup.sh"
])

print("🎉 EC2 setup complete!")

# -----------------------------------------------------------
# 5️⃣ BUILD REACT APP
# -----------------------------------------------------------
print("⚡ Building React app...")
run_cmd(["npm", "install"], cwd=app_dir)
run_cmd(["npm", "run", "build"], cwd=app_dir)
build_dir = os.path.join(app_dir, "build")

# -----------------------------------------------------------
# 6️⃣ UPLOAD BUILD TO EC2
# -----------------------------------------------------------
print("📦 Uploading React build to EC2...")

# Remove old files on EC2
run_cmd([
    "ssh", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, f"{user}@{ec2_ip}", f"sudo rm -rf {remote_path}*"
])

# Upload new build using rsync
run_cmd([
    "rsync", "-avz", "-e",
    f"ssh -o StrictHostKeyChecking=no -i {key_path}",
    f"{build_dir}/", f"{user}@{ec2_ip}:{remote_path}"
])

# -----------------------------------------------------------
# ✅ DEPLOY COMPLETE
# -----------------------------------------------------------
print("🚀✅ React app deployed successfully!")
print(f"🌐 Access your web server at: http://{ec2_ip}")
