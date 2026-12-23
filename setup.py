from setuptools import setup

setup(
    name="docker-image-pusher",
    version="0.1.0",
    description="Sync Docker images to Aliyun Container Registry (AI-friendly CLI)",
    packages=["docker_image_pusher"],
    python_requires=">=3.8",
    entry_points={
        "console_scripts": [
            "docker-image-pusher=docker_image_pusher.cli:main",
            "dip=docker_image_pusher.cli:main",
        ],
    },
)
