from setuptools import find_packages, setup


# Bridge 和 Core 共用同一份生成的 JSON；构建 wheel 时把它们装在 Voxkin 包内。
setup(
    packages=[*find_packages(where="src"), "voxkin._bridge_data"],
    package_dir={"": "src", "voxkin._bridge_data": "bridge/skills"},
)
