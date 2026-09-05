# Vatti Smart Home

华帝智慧家 Home Assistant 自定义集成。

完整文档见仓库根目录 [README.md](../../README.md)：安装步骤、配置流程、token 独占说明、实体映射、联动方案、已知限制与故障排查。

## 目录结构

```
vatti_smart_ha/
├── manifest.json          # 集成元数据
├── const.py               # 端点、配置键、常量
├── exceptions.py          # 异常体系
├── signing.py             # 请求签名（外层字典序 + 嵌套 HashMap 序）
├── api.py                 # 异步客户端：登录、设备、状态、RRPC、场景
├── captcha.py             # 滑块票据解析与本地滑块页托管
├── captcha_assets/        # 滑块页面与 GT4 加载脚本
├── config_flow.py         # 配置流 / 重新认证流 / 选项流
├── coordinator.py         # 数据协调器：轮询、退避、场景同步
├── models.py              # 设备与状态数据模型
├── device.py              # 产品能力注册表（字段规格）
├── entity.py              # 实体基类
├── water_heater.py        # water_heater 平台
├── fan.py                 # fan 平台
├── switch.py              # switch 平台（电源/功能位/场景启停）
├── sensor.py              # sensor 平台（规格内 + 动态发现）
├── binary_sensor.py       # binary_sensor 平台（在线/故障）
├── button.py              # button 平台（刷新）
├── services.py            # 服务注册
├── services.yaml          # 服务定义
└── translations/          # 界面翻译
```
