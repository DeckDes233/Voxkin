import sys

from voxkin.agent import goal_runtime

# 旧入口、调试常量和生产运行器使用同一个模块实例。
sys.modules[__name__] = goal_runtime
