#!/bin/bash
# setup.sh — prepare EC2 for hosting React app

# 1️⃣ Update packages
sudo apt update -y

# 2️⃣ Install Nginx (this will serve our React app)
sudo apt install -y nginx

# 3️⃣ Start and enable Nginx
sudo systemctl start nginx
sudo systemctl enable nginx

# 4️⃣ Clear default Nginx HTML folder
sudo rm -rf /var/www/html/*

# 5️⃣ Create a folder for React app
sudo mkdir -p /var/www/html/

echo "✅ EC2 setup complete! Ready for React app."
