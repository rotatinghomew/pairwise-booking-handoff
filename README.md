# 设备预约分营后的成对主体与认领

预约平台拆分使用本地身份方、依赖方登记处和预约受理方提供的联调资料。回调均指向本机演练，不发送外部请求。

## 联调资料

`inputs/` 中每份 JSON 以该来源自己的记录编号为键。记录编号作用于对应来源，检测时可同时查询原始编号与业务引用。相关内容均为合成，回环只读来源用于本机开发。

- `relying.json`。同一 sector 的获准客户端共享一个成对身份域。回调 URI 逐条登记。revision 标明依赖方登记的有效代次，at 是停用或新登记的生效秒数。disabled 是登记处实际报告。
- `login.json`。本人核验事实以 issuer 及 subject 唯一区分，issuer 的 subject 为身份端内部标识，禁止由运营端用作跨扇区索引。一次交互有明确的客户端、回调及本人出示的演练修订。 local-issuer 公布本机 issuer、签名算法和本地时间约定。登记的 .invalid 地址是依赖方预先约定的标识，可通过本地模拟接口交换，不能向公网请求。
- `bookings.json`。预约登记号全站唯一，resource 属于相应承办单位。新旧记录有独立的 revision 和更新时间。time 为 UTC 时段，连同资源号一起识别用户看到的约定。
- `claims.json`。用户确认记录由身份端提供，给定依赖方运营人、客户端及其登记修订、预约、所见预约修订和本人主体。观察时间以开始后的秒数计。

## 运行

使用 CPython 3.11。本机的依赖方登记使用 RS256。联调环境依赖 OpenSSL 3，不需要访问外部身份方。

查看来源或读取一项观测。

```bash
python3 source_reader.py show
python3 source_reader.py show relying old
python3 source_reader.py serve --port 8172
```

读取端只监听回环地址。使用 `GET /observations` 列出来源，`GET /observations/{source}` 读一份原始资料，`GET /observations/{source}/{record}` 取一项记录。未登记的来源或记录返回 404。通过 `--inputs` 可以连接另一组相同格式的本地资料。

执行资料与联调入口检查。

```bash
python3 -m unittest discover -s tests -v
```
