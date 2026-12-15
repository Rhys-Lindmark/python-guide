from setuptools import find_packages, setup

with open("requirements.in") as f:
    install_requires = [line.strip() for line in f if line.strip()]

setup(
    name="orders",
    version="0.1.0",
    packages=find_packages(exclude=["tests"]),
    install_requires=install_requires,
    python_requires=">=3.8",
    entry_points={"console_scripts": ["orders=orders.cli:main"]},
)
