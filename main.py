import asyncio
import re
import time
from tempfile import TemporaryDirectory
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.star.filter.command import GreedyStr


MAX_QUERY_LENGTH = 80
ALBUM_ID_PATTERN = re.compile(r"^[0-9]{1,12}$")


def is_group(event: AstrMessageEvent) -> bool:
    return event.get_platform_name() == "aiocqhttp" and bool(event.get_group_id())


class JMComicBot(Star):
    """群聊 JMComic 搜索与图片合并转发命令。"""

    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.config = config
        self.download_dir = StarTools.get_data_dir("jmcomic_bot") / "downloads"
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.search_semaphore = asyncio.Semaphore(3)
        self.download_semaphore = asyncio.Semaphore(1)
        self.active_groups: set[str] = set()

    def _group_allowed(self, event: AstrMessageEvent) -> bool:
        entries = self.config.get("group_whitelist", [])
        if not isinstance(entries, list):
            entries = [entries]
        groups = {str(entry).strip() for entry in entries}
        groups.discard("")
        return not groups or str(event.get_group_id()) in groups

    @filter.command("本子搜")
    async def search(self, event: AstrMessageEvent, query: GreedyStr):
        """在 JMComic 站内搜索并返回作品编号和标题。"""
        if not is_group(event):
            yield event.plain_result("这个命令请在 QQ 群里使用。")
            return
        if not self._group_allowed(event):
            return
        query = query.strip()
        if not query or len(query) > MAX_QUERY_LENGTH:
            yield event.plain_result(f"用法：/本子搜 关键词（最多 {MAX_QUERY_LENGTH} 字）")
            return

        async with self.search_semaphore:
            try:
                page = await asyncio.wait_for(
                    asyncio.to_thread(self._search_sync, query),
                    timeout=45,
                )
            except asyncio.TimeoutError:
                yield event.plain_result("搜索超时，请稍后再试。")
                return
            except Exception as exc:
                logger.warning(
                    "JMComic search failed: %s: %s", type(exc).__name__, exc
                )
                yield event.plain_result("搜索失败，请稍后再试。")
                return

        max_results = max(1, min(10, int(self.config.get("max_search_results", 5))))
        results = list(page.iter_id_title())[:max_results]
        if not results:
            yield event.plain_result("没有搜到结果。")
            return
        lines = ["JMComic 搜索结果："]
        lines.extend(
            f"{index}. [{album_id}] {title}"
            for index, (album_id, title) in enumerate(results, 1)
        )
        lines.append("用 /本子下 车号 查看图片聊天记录。")
        yield event.plain_result("\n".join(lines))

    @staticmethod
    def _search_sync(query: str):
        from jmcomic import JmOption

        return JmOption.default().new_jm_client().search_site(search_query=query, page=1)

    @filter.command("本子下")
    async def download(self, event: AstrMessageEvent, album_id: GreedyStr):
        """下载指定车号并在当前 QQ 群发送图片聊天记录。"""
        if not is_group(event):
            yield event.plain_result("这个命令请在 QQ 群里使用。")
            return
        if not self._group_allowed(event):
            return
        album_id = album_id.strip()
        if not ALBUM_ID_PATTERN.fullmatch(album_id):
            yield event.plain_result("用法：/本子下 纯数字车号")
            return

        group_id = str(event.get_group_id())
        if group_id in self.active_groups:
            return
        self.active_groups.add(group_id)
        try:
            yield event.plain_result("收到喵！正在打包喵！")
            timeout = max(60, min(1800, int(self.config.get("download_timeout_seconds", 600))))
            async with self.download_semaphore:
                task = asyncio.create_task(asyncio.to_thread(self._download_sync, album_id))
                try:
                    pages = await asyncio.wait_for(asyncio.shield(task), timeout)
                except TimeoutError:
                    logger.warning("JM%s download timed out", album_id)
                    await asyncio.gather(task, return_exceptions=True)
                    return
                except Exception as exc:
                    logger.warning("JM%s download failed: %s", album_id, exc)
                    return

                label = f"JM{album_id} · 共 {len(pages)} 页"
                try:
                    receipt = await self._forward(event, pages, label)
                    if not isinstance(receipt, dict) or not receipt.get("message_id"):
                        logger.warning("JMComic forward unconfirmed: %s; sending PDF", label)
                        receipt = await self._send_pdf(event, pages, album_id)
                        logger.info("JMComic PDF receipt: %s, id=%s", label, receipt["message_id"])
                        return
                    logger.info("JMComic forward confirmed: %s, id=%s", label, receipt["message_id"])
                except Exception as exc:
                    logger.warning("JMComic forward failed (%s): %s", label, exc)
        finally:
            self.active_groups.discard(group_id)

    @staticmethod
    def _make_pdf(pages, path):
        from io import BytesIO
        from PIL import Image
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas

        pdf = Canvas(str(path), pageCompression=1)
        pdf.setTitle(path.stem)
        for page in pages:
            with Image.open(page) as image:
                width, height = image.size
                pdf.setPageSize((width, height))
                buf = BytesIO()
                image.convert("RGB").save(buf, "JPEG", quality=90, optimize=True)
                buf.seek(0)
                pdf.drawImage(ImageReader(buf), 0, 0, width, height)
                pdf.showPage()
        pdf.save()

    async def _send_pdf(self, event, pages, album_id):
        shared = Path(__file__).resolve().parents[2] / "data/snowluma-docker"
        parent = shared / "jm-outbox" if shared.is_dir() else self.download_dir
        with TemporaryDirectory(dir=parent) as tmp:
            folder = Path(tmp)
            folder.chmod(0o755)
            path = folder / f"JM{album_id}.pdf"
            await asyncio.to_thread(self._make_pdf, pages, path)
            path.chmod(0o644)
            target = Path("/app/data/jm-outbox") / folder.name / path.name if shared.is_dir() else path
            logger.info("JMComic PDF %s bytes=%d", path.name, path.stat().st_size)
            return await event.bot.call_action(
                "send_group_msg", group_id=int(event.get_group_id()),
                message=[{"type": "file", "data": {"name": path.name, "file": target.as_uri()}}],
            )

    @staticmethod
    def _prepare_images(pages, folder):
        from PIL import Image

        folder.chmod(0o755)
        strips = []
        batch = []
        height = 0

        def flush():
            dest = folder / f"{len(strips):03}.jpg"
            with Image.new("RGB", (max(im.width for im in batch), height), "white") as strip:
                y = 0
                for im in batch:
                    strip.paste(im, ((strip.width - im.width) // 2, y))
                    y += im.height
                    im.close()
                strip.save(dest, quality=88, optimize=True)
            dest.chmod(0o644)
            strips.append((dest.name, len(batch)))
            batch.clear()

        for page in pages:
            with Image.open(page) as image:
                image.thumbnail((1080, 7200), Image.Resampling.LANCZOS)
                if batch and (height + image.height > 7200 or len(batch) == 5):
                    flush()
                    height = 0
                batch.append(image.convert("RGB"))
                height += image.height
        if batch:
            flush()
        logger.info("JMComic strip page counts: %s", [count for _, count in strips])
        return strips

    @staticmethod
    async def _bot_name(event):
        uid = int(event.get_self_id())
        for action, params in (
            ("get_login_info", {}),
            ("get_group_member_info", {"group_id": int(event.get_group_id()), "user_id": uid}),
        ):
            try:
                info = await asyncio.wait_for(event.bot.call_action(action, self_id=uid, **params), 5)
                for key in ("nickname", "card"):
                    name = str(info.get(key) or "").strip()
                    if name:
                        return name
            except Exception as exc:
                logger.warning("JMComic %s failed: %s", action, exc)
        return str(uid)

    async def _forward(self, event, pages, label):
        shared = Path(__file__).resolve().parents[2] / "data/snowluma-docker"
        parent = shared / "jm-outbox" if shared.is_dir() else self.download_dir
        parent.mkdir(exist_ok=True)
        if shared.is_dir():
            parent.chmod(0o755)
        with TemporaryDirectory(dir=parent) as tmp:
            folder = Path(tmp)
            strips = await asyncio.to_thread(self._prepare_images, pages, folder)
            remote = Path("/app/data/jm-outbox") / folder.name if shared.is_dir() else folder
            sender = {"uin": str(event.get_self_id()), "name": await self._bot_name(event)}
            messages = []
            for filename, _ in strips:
                content = [{"type": "image", "data": {"file": (remote / filename).as_uri()}}]
                messages.append({"type": "node", "data": {**sender, "content": content}})
            group = int(event.get_group_id())
            uid = int(event.get_self_id())
            started = int(time.time())
            try:
                receipt = await event.bot.call_action(
                    "send_group_forward_msg", group_id=group, self_id=uid,
                    messages=messages, summary=label,
                )
            except Exception as exc:
                if "no message receipt" not in str(exc) and "timeout" not in str(exc).lower():
                    raise
                receipt = None
            if isinstance(receipt, dict) and receipt.get("message_id"):
                return receipt

            # Never resend an ambiguous submission. Only accept a matching self echo.
            await asyncio.sleep(2)
            history = await asyncio.wait_for(event.bot.call_action(
                "get_group_msg_history", group_id=group, self_id=uid, count=12,
            ), timeout=8)
            for msg in history.get("messages", []):
                if (str(msg.get("user_id")) != str(uid)
                        or int(msg.get("time") or 0) < started
                        or not msg.get("message_id")):
                    continue
                for part in msg.get("message") or []:
                    if (isinstance(part, dict) and part.get("type") in ("forward", "json")
                            and label in str(part.get("data"))):
                        return {"message_id": msg["message_id"]}
            return None

    def _download_sync(self, album_id: str) -> list[Path]:
        from jmcomic import JmOption

        option = JmOption.construct({"dir_rule": {
            "base_dir": str(self.download_dir / "albums"), "rule": "Bd_Aid_Pid"
        }})
        album, downloader = option.download_album(album_id, check_exception=True)
        chapters = downloader.download_success_dict[album]
        pages = [
            Path(image.save_path)
            for chapter in sorted(chapters, key=lambda item: item.index)
            for _, image in sorted(chapters[chapter], key=lambda pair: pair[1].index)
        ]
        if not pages or not all(page.is_file() for page in pages):
            raise FileNotFoundError("Missing downloaded pages")
        return pages
