import string
import re
from pydantic import conset
from datetime import datetime, time, timedelta

from astrbot.api.event import filter, AstrMessageEvent, MessageEventResult
from astrbot.api.star import Context, Star, register
from astrbot.api import logger
from astrbot.core.conversation_mgr import Conversation
from astrbot.core.agent.message import (
    AssistantMessageSegment,
    UserMessageSegment,
    TextPart,
)
from pathlib import Path
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.agent.tool import ToolSet
from astrbot.core.provider.entities import ProviderRequest


@register("schedule_helper", "YourName", "AI日程记忆插件", "2.1.0")
class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.context = context
        # 缓存今天的日程，避免重复读取文件
        self._today_schedule = None
        self._today_date = None

    async def initialize(self):
        """插件初始化"""
        pass

    def _get_file_path(self, date_str: str = "") -> Path:
        """获取指定日期的日程文件路径，默认今天"""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        save_dir = Path(get_astrbot_data_path()) / "plugin_data" / "astrbot_plugin_date_list_for_ai"
        return save_dir / f"{date_str}.md"

    def _get_today_file_path(self) -> Path:
        """获取今天的日程文件路径（兼容旧代码）"""
        return self._get_file_path()

    def _load_schedule(self, date_str: str = "") -> str:
        """加载指定日期的日程表内容，默认今天"""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        
        # 如果已经缓存了该日期的日程，直接返回
        if self._today_date == date_str and self._today_schedule is not None:
            return self._today_schedule
        
        # 否则读取文件
        file_path = self._get_file_path(date_str)
        if file_path.exists():
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                # 只缓存今天的日程
                if date_str == datetime.now().strftime("%Y-%m-%d"):
                    self._today_schedule = content
                    self._today_date = date_str
                return content
            except Exception as e:
                logger.error(f"读取日程表失败: {e}")
                return ""
        return ""

    def _load_today_schedule(self) -> str:
        """加载今天的日程表内容（兼容旧代码）"""
        return self._load_schedule()

    def _check_schedule_exists(self) -> bool:
        """检查今天的日程表是否已存在"""
        file_path = self._get_today_file_path()
        return file_path.exists()

    def _parse_schedule_items(self, content: str) -> list:
        """
        解析日程表内容，返回 [(start_time, end_time, items), ...]
        时间段格式：### HH:MM - HH:MM
        """
        items = []
        # 匹配时间段行：### 8:00 - 8:30 或 ### 08:00 - 08:30
        pattern = r'###\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*\n((?:(?:-|\s*\*).*(?:\n|$))+)'
        
        for match in re.finditer(pattern, content):
            start_h, start_m = int(match.group(1)), int(match.group(2))
            end_h, end_m = int(match.group(3)), int(match.group(4))
            item_text = match.group(5).strip()
            
            start_time = time(start_h, start_m)
            end_time = time(end_h, end_m)
            items.append((start_time, end_time, item_text))
        
        return items

    def _get_current_and_past_schedules(self, content: str) -> tuple:
        """
        获取当前时间段以及之前所有时间段的日程
        返回：(已完成的日程列表, 当前进行的日程, 是否正在进行)
        格式：([(time_str, items), ...], (time_str, items), is_ongoing)
        """
        now = datetime.now().time()
        schedule_items = self._parse_schedule_items(content)
        
        if not schedule_items:
            return [], None, False
        
        past_items = []
        current_item = None
        is_ongoing = False
        
        for start_time, end_time, item_text in schedule_items:
            time_str = f"{start_time.strftime('%H:%M')} - {end_time.strftime('%H:%M')}"
            
            if start_time <= now <= end_time:
                # 当前正在进行
                current_item = (time_str, item_text)
                is_ongoing = True
            elif end_time < now:
                # 已经过去的日程
                past_items.append((time_str, item_text))
        
        # 如果没有正在进行的，找最后一个已完成的作为当前
        if not current_item and past_items:
            current_item = past_items[-1]
            past_items = past_items[:-1]
        
        return past_items, current_item, is_ongoing

    @filter.on_llm_request()
    async def inject_schedule_to_prompt(self, event: AstrMessageEvent, request: ProviderRequest):
        """
        在每次 LLM 请求前，将今天和昨天的日程表注入到 system_prompt 中
        这样 AI 就能根据日程表来回答问题了
        """
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        
        today_schedule = self._load_schedule(today_str)
        yesterday_schedule = self._load_schedule(yesterday_str)
        
        if (today_schedule or yesterday_schedule) and request:
            schedule_sections = []
            
            if yesterday_schedule:
                schedule_sections.append(f"""【重要：这是昨天（{yesterday_str}）的日程表】\n{yesterday_schedule}\n【昨天日程表结束】""")
            
            if today_schedule:
                schedule_sections.append(f"""【重要：这是今天（{today_str}）的日程表】\n{today_schedule}\n【今天日程表结束】""")
            
            schedule_body = "\n\n".join(schedule_sections)
            
            schedule_prompt = f"""

{schedule_body}

请注意：
1. 你要根据上述日程表来回答用户的问题
2. 当用户问你今天/昨天做了什么、有没有做某事时，参考日程表回答
3. 保持你原本的人格和语气，自然地提及日程表中的内容
4. 不要直接背诵日程表，而是像回忆自己的经历一样回答
"""
            if request.system_prompt:
                request.system_prompt += schedule_prompt
            else:
                request.system_prompt = schedule_prompt
            
            total_len = len(today_schedule) + len(yesterday_schedule)
            logger.debug(f"已注入昨日和今日日程表到 prompt，总长度: {total_len}")

    @filter.llm_tool(name="generate_schedule")
    async def generate_schedule_tool(self, event: AstrMessageEvent, content: str, title: str = ""):
        '''
        生成今天的完整日程表。当用户要求生成日程表时调用。
        【重要】根据现在的人格生成对应日程表，以自己人格应该做的事情为主，日程表里不要跟用户互动
        【重要】如果当天的日程表文件已存在，则跳过生成，提示用户今天的日程表已经存在
        
        Args:
            content(string): 完整的日程表内容（markdown格式）
            title(string): 日程表标题，默认为"YYYY-MM-DD日程表"
        '''
        today = datetime.now().strftime("%Y-%m-%d")
        
        # 检查今天的日程表是否已存在
        if self._check_schedule_exists():
            return f"今天的日程表（{today}.md）已经存在，每天只能生成一次。如需查看，请让用户使用 /查看日程 命令。"
        
        filename = f"{today}.md"
        
        if not title:
            title = f"{today}日程表"
        
        save_dir = Path(get_astrbot_data_path()) / "plugin_data" / "astrbot_plugin_date_list_for_ai"
        save_dir.mkdir(parents=True, exist_ok=True)
        file_path = save_dir / filename
        
        try:
            # 添加标题
            full_content = f"# {title}\n\n{content}"
            
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(full_content)
            
            # 更新缓存
            self._today_schedule = full_content
            self._today_date = today
            
            # 清理过期日程文件（只保留昨天和今天）
            self._cleanup_old_schedules()
            
            return f"已生成并保存今日日程表：{file_path}"
        except Exception as e:
            return f"保存失败：{str(e)}"

    def _get_date_from_param(self, param: str) -> tuple:
        """
        解析参数获取日期
        返回：(date_str, display_name)
        """
        now = datetime.now()
        
        if param == "昨天":
            yesterday = now - timedelta(days=1)
            return yesterday.strftime("%Y-%m-%d"), "昨天"
        else:
            return now.strftime("%Y-%m-%d"), "今天"

    def _cleanup_old_schedules(self):
        """清理过期的日程文件，只保留昨天和今天的"""
        save_dir = Path(get_astrbot_data_path()) / "plugin_data" / "astrbot_plugin_date_list_for_ai"
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        
        # 遍历目录中的所有 .md 文件
        if save_dir.exists():
            for file_path in save_dir.glob("*.md"):
                # 提取文件名中的日期
                try:
                    filename = file_path.stem  # 获取不带扩展名的文件名
                    # 检查是否是有效的日期格式
                    datetime.strptime(filename, "%Y-%m-%d")
                    # 如果不是今天或昨天的文件，删除
                    if filename not in [today_str, yesterday_str]:
                        file_path.unlink()
                        logger.info(f"已删除过期日程文件: {file_path.name}")
                except ValueError:
                    # 文件名不是日期格式，跳过
                    continue

    @filter.command("查看日程")
    async def view_schedule(self, event: AstrMessageEvent, param: str = ""):
        """手动命令：查看日程表，支持参数"昨天"查看昨天日程
        
        用法：
        /查看日程       - 查看今天日程
        /查看日程 昨天   - 查看昨天日程
        """
        # 解析参数
        if param and param.strip():
            param = param.strip()
        else:
            param = "今天"
        
        date_str, display_name = self._get_date_from_param(param)
        schedule = self._load_schedule(date_str)
        
        if not schedule:
            yield event.plain_result(f"{display_name}（{date_str}）还没有日程表哦~")
            return
        
        # 昨天的日程直接显示全部，不计算当前时间
        if display_name == "昨天":
            result = f"📅 {display_name}（{date_str}）的日程表：\n\n{schedule}"
            yield event.plain_result(result)
            return
        
        # 今天的日程显示当前及之前的
        past_items, current_item, is_ongoing = self._get_current_and_past_schedules(schedule)
        now_str = datetime.now().strftime("%H:%M")
        
        if current_item:
            lines = []
            lines.append(f"⏰ 现在是 {now_str}，今天已完成的日程：")
            lines.append("")
            
            # 显示已完成的日程
            for time_str, items in past_items:
                lines.append(f"✅ 【{time_str}】")
                lines.append(items)
                lines.append("")
            
            # 显示当前日程
            current_time_str, current_items = current_item
            if is_ongoing:
                lines.append(f"👉 【{current_time_str}】（进行中）")
            else:
                lines.append(f"✅ 【{current_time_str}】（已完成）")
            lines.append(current_items)
            
            result = f"📅 今天的日程表：\n\n{schedule}\n\n{'='*40}\n" + "\n".join(lines)
            yield event.plain_result(result)
        else:
            yield event.plain_result(f"📅 今天的日程表：\n\n{schedule}")

    @filter.command("清除日程缓存")
    async def clear_cache(self, event: AstrMessageEvent):
        """清除日程缓存（调试用）"""
        self._today_schedule = None
        self._today_date = None
        yield event.plain_result("日程缓存已清除！")

    async def terminate(self):
        """插件卸载时调用"""
        pass
