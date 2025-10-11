import subprocess
import json
import time
import os

# Paths
terraform_dir = "../terraform" if os.path.basename(os.getcwd()) == "scripts" else "terraform"
app_dir = "../app" if os.path.basename(os.getcwd()) == "scripts" else "app"
key_path = "../aws_auto.pem"
setup_script = "setup.sh"
user = "ubuntu"
remote_path = "/var/www/html/"

# 1️⃣ Terraform init & apply
print("🚀 Running Terraform...")
subprocess.run(["terraform", "init"], cwd=terraform_dir, check=True)
subprocess.run(["terraform", "apply", "-auto-approve"], cwd=terraform_dir, check=True)

# 2️⃣ Fetch EC2 Public IP safely
print("🔍 Fetching EC2 Public IP...")
output = subprocess.check_output(["terraform", "output", "-json"], cwd=terraform_dir)
output_str = output.decode("utf-8").strip()

# Extract JSON only (ignore extra logs)
start_idx = output_str.find("{")
end_idx = output_str.rfind("}") + 1
if start_idx == -1 or end_idx == -1:
    raise Exception("Terraform output is not valid JSON")
json_str = output_str[start_idx:end_idx]

data = json.loads(json_str)
ec2_ip = data["instance_public_ip"]["value"]
print(f"✅ EC2 Instance IP: {ec2_ip}")

# 3️⃣ Wait for EC2 to fully start
print("🕐 Waiting 30 seconds for EC2 to be ready...")
time.sleep(30)

# 4️⃣ Upload & run setup.sh
print("💻 Uploading and running setup.sh on EC2...")
subprocess.run([
    "scp", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, setup_script, f"{user}@{ec2_ip}:/home/ubuntu/"
], check=True)

subprocess.run([
    "ssh", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, f"{user}@{ec2_ip}", "bash setup.sh"
], check=True)

print("🎉 EC2 setup complete!")

# 5️⃣ Build React app
print("⚡ Building React app...")
subprocess.run(["npm", "install"], cwd=app_dir, check=True)
subprocess.run(["npm", "run", "build"], cwd=app_dir, check=True)
build_dir = os.path.join(app_dir, "build")

# 6️⃣ Upload React build to EC2
print("📦 Uploading React build to EC2...")

# Remove old files on EC2
subprocess.run([
    "ssh", "-o", "StrictHostKeyChecking=no",
    "-i", key_path, f"{user}@{ec2_ip}", f"sudo rm -rf {remote_path}*"
], check=True)

# Upload build folder using rsync for reliability
subprocess.run([
    "rsync", "-avz", "-e",
    f"ssh -o StrictHostKeyChecking=no -i {key_path}",
    f"{build_dir}/", f"{user}@{ec2_ip}:{remote_path}"
], check=True)

print("🚀✅ React app deployed successfully!")
print(f"🌐 Access your web server at: http://{ec2_ip}")
