from typing import Optional, Tuple, Dict, Any
from abc import abstractmethod
import logging
import requests
import json
import re
from .base_client import BaseClient, UnsupportedDocumentTypeError, log_content_preview

logger = logging.getLogger(__name__)
DEFAULT_HTTP_TIMEOUT = 15
DOCUMENT_HTTP_TIMEOUT = 30


class BaseLarkClient(BaseClient):
    """飞书/Lark客户端基类"""
    
    def __init__(self, app_id: str, app_secret: str):
        super().__init__(app_id, app_secret)

    # 抽象方法 - Lark系列平台必须实现
    @property
    @abstractmethod
    def base_url(self) -> str:
        """API基础URL"""
        pass
    
    @property
    def auth_url(self) -> str:
        return f"{self.base_url}/authen/v1/index"
    
    @property
    def token_url(self) -> str:
        return f"{self.base_url}/auth/v3/tenant_access_token/internal/"
        
    @property
    @abstractmethod
    def platform_name(self) -> str:
        """平台名称，用于日志和文档类型"""
        pass
    
    # Lark系列共享的实现方法
    def get_tenant_access_token(self, app_id: Optional[str] = None, app_secret: Optional[str] = None) -> str:
        """获取tenant_access_token - Lark系列实现"""
        url = self.token_url
        
        # 如果没有指定app_id，使用当前配置的应用ID
        if app_id is None:
            app_id = self.app_id
            app_secret = self.app_secret
        
        resp = requests.post(
            url,
            json={
                "app_id": app_id,
                "app_secret": app_secret,
            },
            timeout=DEFAULT_HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            raise requests.HTTPError(
                f"{self.platform_name} get_tenant_access_token failed: code={data.get('code')}, msg={data.get('msg')}",
                response=resp,
            )
        return data["tenant_access_token"]
    
    def get_supported_document_types(self) -> set:
        """Lark系列支持的文档类型"""
        return {
            'doc', 'docx',      # 飞书文档
            'minutes',           # 飞书妙记
            'wiki_node',        # 知识库节点
        }
    
    def get_unsupported_document_types(self) -> set:
        """Lark系列暂不支持但可识别的文档类型"""
        return {
            'sheet',            # 电子表格
            'bitable',          # 多维表格
        }
    
    def parse_url(self, url: str) -> Tuple[Optional[str], Optional[str]]:
        """解析URL，返回(url_type, token) - Lark系列实现"""
        # 新版文档
        m = re.match(r"https://[^/]+/docx/([a-zA-Z0-9]+)", url)
        if m:
            return "docx", m.group(1)
        # 旧版文档
        m = re.match(r"https://[^/]+/docs/([a-zA-Z0-9]+)", url)
        if m:
            return "doc", m.group(1)
        # 电子表格
        m = re.match(r"https://[^/]+/sheets/([a-zA-Z0-9]+)", url)
        if m:
            return "sheet", m.group(1)
        # 多维表格
        m = re.match(r"https://[^/]+/base/([a-zA-Z0-9]+)", url)
        if m:
            return "bitable", m.group(1)
        # 知识库节点
        m = re.match(r"https://[^/]+/wiki/([a-zA-Z0-9]+)", url)
        if m:
            return "wiki_node", m.group(1)
        # 会议纪要
        m = re.match(r"https://[^/]+/minutes/([a-zA-Z0-9]+)", url)
        if m:
            return "minutes", m.group(1)
        # 其他类型
        return None, None
    
    def get_content_from_source_with_token(self, url: str, access_token: str) -> Tuple[Optional[str], Optional[str]]:
        """从源获取内容 - Lark系列实现"""
        url_type, token = self.parse_url(url)
        if not url_type or not token:
            logger.error(f"无法解析URL: {url}")
            return None, None
        
        logger.info(f"开始获取{self.platform_name}内容，类型: {url_type}, token: {token}")
        
        try:
            # 检查文档类型是否支持
            self.check_document_type_support(url_type, url)
            
            # 根据URL类型获取内容
            content = None
            if url_type in ['doc', 'docx']:
                # 文档类型 - 优先获取markdown格式，失败则获取原始内容
                content = self._get_document_markdown(token, access_token)
                if not content:
                    content = self._get_document_content(token, access_token, url_type)
            elif url_type == 'minutes':
                # 飞书妙记类型
                content = self._get_minutes_content(token, access_token)
            elif url_type == 'wiki_node':
                # 知识库节点类型
                content = self._get_wiki_node_content(token, access_token)
            else:
                logger.error(f"不支持的{self.platform_name}文档类型: {url_type}")
                return None, None
            
            if not content:
                logger.error(f"无法获取内容: {url}")
                return None, url_type
            
            logger.info(f"获取到内容，{log_content_preview(content, prefix='内容预览')}")
            
            # 统一文档类型命名
            if url_type in ['doc', 'docx']:
                document_type = f'{self.platform_name}_doc'
            elif url_type == 'minutes':
                document_type = f'{self.platform_name}_minute'
            else:
                document_type = f'{self.platform_name}_{url_type}'
            
            return content, document_type
            
        except UnsupportedDocumentTypeError:
            # 重新抛出不支持类型异常
            raise
        except Exception as e:
            logger.error(f"获取{self.platform_name}内容失败: {e}")
            return None, None

    def check_document_type_support(self, url_type: str, url: str) -> None:
        """检查文档类型是否支持 - Lark系列重写"""
        if url_type in self.get_unsupported_document_types():
            type_names = {
                'sheet': '电子表格',
                'bitable': '多维表格'
            }
            type_name = type_names.get(url_type, url_type)
            raise UnsupportedDocumentTypeError(f"暂不支持{type_name}内容获取: {url}")
        
        if url_type not in self.get_supported_document_types():
            raise UnsupportedDocumentTypeError(f"不支持的{self.platform_name}内容类型: {url_type}")
    
    def _get_document_markdown(self, token: str, access_token: str) -> Optional[str]:
        """获取文档markdown格式内容"""
        url = f"{self.base_url}/docs/v1/content"
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {
            "doc_token": token,
            "doc_type": "docx",
            "content_type": "markdown"
        }
        
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()
            
            data = resp.json()
            if data.get("code") == 0:
                content = data.get("data", {}).get("content", "")
                logger.info(f"成功获取{self.platform_name}文档markdown内容: {log_content_preview(content)}")
                return content
            else:
                logger.warning(f"获取{self.platform_name}文档markdown内容失败: {data}")
                return None
        except Exception as e:
            logger.warning(f"获取{self.platform_name}文档markdown内容异常: {e}")
            return None
    
    def _get_document_content(self, token: str, access_token: str, doc_type: str) -> Optional[str]:
        """获取文档原始内容"""
        url = f"{self.base_url}/docx/v1/documents/{token}/raw_content"
        headers = {"Authorization": f"Bearer {access_token}"}
        
        try:
            resp = requests.get(url, headers=headers, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()
            
            data = resp.json()
            if data.get("code") == 0:
                content = data.get("data", {}).get("content", "")
                logger.info(f"成功获取{self.platform_name}文档原始内容: {log_content_preview(content)}")
                return content
            else:
                logger.error(f"获取{self.platform_name}文档原始内容失败: {data}")
                return None
        except Exception as e:
            logger.error(f"获取{self.platform_name}文档原始内容异常: {e}")
            return None
    
    def _get_wiki_node_content(self, token: str, access_token: str) -> Optional[str]:
        """获取知识库节点内容"""
        # 首先获取节点详情
        node_info = self._get_node_detail(access_token, token)
        if node_info is None:
            logger.error(f"无法获取知识库节点详情: {token}")
            return None
        
        # 从节点信息中获取obj_type和obj_token
        obj_type = None
        obj_token = None
        if "node" in node_info:
            obj_type = node_info["node"]["obj_type"]
            obj_token = node_info["node"]["obj_token"]
        else:
            obj_type = node_info.get("obj_type")
            obj_token = node_info.get("obj_token")
        
        if not obj_token:
            logger.error(f"无法获取知识库节点的obj_token: {token}")
            return None
        
        # 根据obj_type获取内容
        if obj_type == "docx":
            # 知识库节点指向文档，获取文档内容
            content = self._get_document_markdown(obj_token, access_token)
            if not content:
                content = self._get_document_content(obj_token, access_token, "docx")
            return content
        else:
            logger.error(f"知识库节点类型不支持: {obj_type}")
            return None
    
    def _get_node_detail(self, access_token: str, node_token: str, obj_type: str = None) -> Optional[dict]:
        """获取空间节点详细信息"""
        url = f"{self.base_url}/wiki/v2/spaces/get_node"
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"token": node_token}
        if obj_type:
            params["obj_type"] = obj_type
        
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=DEFAULT_HTTP_TIMEOUT)
            if resp.status_code != 200:
                logger.error(f"访问节点详细信息失败 {node_token}")
                logger.error(resp.text)
                return None
            
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == 0:
                return data.get("data")
            else:
                logger.error(f"获取节点详情失败: {data}")
                return None
        except Exception as e:
            logger.error(f"获取节点详情异常: {e}")
            return None
    
    def _get_minutes_content(self, token: str, access_token: str) -> Optional[str]:
        """获取妙记内容：优先导出文字记录（逐字稿），未读到时降级读取妙记 AI 产物。"""
        transcript = self._get_minutes_transcript(token, access_token)
        if transcript:
            return transcript

        logger.info(
            f"未获取到{self.platform_name}妙记文字记录，尝试降级读取妙记 AI 产物: token={token}"
        )
        return self._get_minutes_artifacts(token, access_token)

    def _get_minutes_transcript(self, token: str, access_token: str) -> Optional[str]:
        """导出妙记文字记录（逐字稿）。"""
        url = f"{self.base_url}/minutes/v1/minutes/{token}/transcript"
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {
            "need_speaker": "true",      # 包含发言人信息
            "need_timestamp": "true",    # 包含时间戳信息
            "file_format": "txt"         # 文件格式，可选：txt, srt
        }

        resp = None
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()

            # 处理二进制流响应
            content = resp.content.decode('utf-8')

            if content and content.strip():
                logger.info(f"成功获取{self.platform_name}会议纪要文字记录: {log_content_preview(content)}")
                return content
            else:
                logger.warning(f"获取{self.platform_name}会议纪要文字记录为空: token={token}")
                return None
        except Exception as e:
            body = resp.text if resp is not None else ""
            status = resp.status_code if resp is not None else None
            logger.error(
                f"获取{self.platform_name}会议纪要文字记录失败: {e}, status={status}, "
                f"{log_content_preview(body, max_length=2000, prefix='响应体')}"
            )
            return None

    def _get_minutes_artifacts(self, token: str, access_token: str) -> Optional[str]:
        """获取妙记 AI 产物（总结、章节、待办、关键词、逐字稿等）。"""
        url = f"{self.base_url}/minutes/v1/minutes/{token}/artifacts"
        headers = {"Authorization": f"Bearer {access_token}"}

        resp = None
        try:
            resp = requests.get(url, headers=headers, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()

            payload = resp.json()
            if payload.get("code") != 0:
                logger.error(
                    f"获取{self.platform_name}妙记 AI 产物失败: code={payload.get('code')}, "
                    f"msg={payload.get('msg')}, token={token}"
                )
                return None

            content = self._format_minutes_artifacts(payload.get("data") or {})
            if content:
                logger.info(f"成功获取{self.platform_name}妙记 AI 产物: {log_content_preview(content)}")
                return content

            logger.warning(f"获取{self.platform_name}妙记 AI 产物为空: token={token}")
            return None
        except Exception as e:
            body = resp.text if resp is not None else ""
            status = resp.status_code if resp is not None else None
            logger.error(
                f"获取{self.platform_name}妙记 AI 产物失败: {e}, status={status}, "
                f"{log_content_preview(body, max_length=2000, prefix='响应体')}"
            )
            return None

    @staticmethod
    def _format_minutes_artifacts(data: Dict[str, Any]) -> Optional[str]:
        """将妙记 AI 产物响应体 data 格式化为可读 Markdown 文本。"""
        if not isinstance(data, dict):
            return None

        sections = []

        summary = data.get("summary")
        if isinstance(summary, str) and summary.strip():
            sections.append(f"## 妙记总结\n{summary.strip()}")

        chapters = data.get("minute_chapters")
        if isinstance(chapters, list):
            chapter_blocks = []
            for chapter in chapters:
                if not isinstance(chapter, dict):
                    continue
                title = chapter.get("title")
                summary_content = chapter.get("summary_content")
                title_text = title.strip() if isinstance(title, str) else ""
                body_text = summary_content.strip() if isinstance(summary_content, str) else ""
                if title_text and body_text:
                    chapter_blocks.append(f"### {title_text}\n{body_text}")
                elif title_text:
                    chapter_blocks.append(f"### {title_text}")
                elif body_text:
                    chapter_blocks.append(body_text)
            if chapter_blocks:
                sections.append("## 妙记章节\n" + "\n\n".join(chapter_blocks))

        todos = data.get("minute_todos")
        if isinstance(todos, list):
            todo_lines = []
            for todo in todos:
                if not isinstance(todo, dict):
                    continue
                todo_content = todo.get("content")
                if not isinstance(todo_content, str) or not todo_content.strip():
                    continue
                checkbox = "[x]" if todo.get("is_done") else "[ ]"
                assignees = todo.get("assignees")
                assignee_names = (
                    [str(a).strip() for a in assignees if a is not None and str(a).strip()]
                    if isinstance(assignees, list)
                    else []
                )
                suffix = f"（负责人：{'、'.join(assignee_names)}）" if assignee_names else ""
                todo_lines.append(f"- {checkbox} {todo_content.strip()}{suffix}")
            if todo_lines:
                sections.append("## 妙记待办\n" + "\n".join(todo_lines))

        keywords = data.get("keywords")
        if isinstance(keywords, list):
            clean_keywords = [
                str(kw).strip() for kw in keywords if kw is not None and str(kw).strip()
            ]
            if clean_keywords:
                sections.append("## 关键词\n" + "、".join(clean_keywords))

        transcript = data.get("transcript")
        if isinstance(transcript, str) and transcript.strip():
            sections.append(f"## 妙记逐字稿\n{transcript.strip()}")

        if not sections:
            return None
        return "\n\n".join(sections)
    
    def _get_sheet_content(self, token: str, access_token: str) -> Optional[str]:
        """获取电子表格内容"""
        url = f"{self.base_url}/sheets/v2/spreadsheets/{token}/values"
        headers = {"Authorization": f"Bearer {access_token}"}
        
        try:
            resp = requests.get(url, headers=headers, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()
            
            data = resp.json()
            if data.get("code") == 0:
                values = data.get("data", {}).get("valueRange", {}).get("values", [])
                content = json.dumps(values, ensure_ascii=False, indent=2)
                logger.info(f"成功获取{self.platform_name}电子表格内容: {log_content_preview(content)}")
                return content
            else:
                logger.error(f"获取{self.platform_name}电子表格内容失败: {data}")
                return None
        except Exception as e:
            logger.error(f"获取{self.platform_name}电子表格内容异常: {e}")
            return None
    
    def _get_bitable_content(self, token: str, access_token: str) -> Optional[str]:
        """获取多维表格内容"""
        url = f"{self.base_url}/bitable/v1/apps/{token}/tables"
        headers = {"Authorization": f"Bearer {access_token}"}
        
        try:
            resp = requests.get(url, headers=headers, timeout=DOCUMENT_HTTP_TIMEOUT)
            resp.raise_for_status()
            
            data = resp.json()
            if data.get("code") == 0:
                tables = data.get("data", {}).get("items", [])
                content = json.dumps(tables, ensure_ascii=False, indent=2)
                logger.info(f"成功获取{self.platform_name}多维表格内容: {log_content_preview(content)}")
                return content
            else:
                logger.error(f"获取{self.platform_name}多维表格内容失败: {data}")
                return None
        except Exception as e:
            logger.error(f"获取{self.platform_name}多维表格内容异常: {e}")
            return None
    
    def send_message(self, receive_id: str, token: str, text: str, receive_id_type: str = "open_id", msg_type: str = "text") -> Dict[str, Any]:
        """发送消息"""
        url = f"{self.base_url}/im/v1/messages"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8"
        }
        
        content = {"text": text} if msg_type == "text" else text
        payload = {
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": json.dumps(content, ensure_ascii=False)
        }
        params = {"receive_id_type": receive_id_type}
        
        resp = requests.post(
            url,
            params=params,
            headers=headers,
            data=json.dumps(payload),
            timeout=DEFAULT_HTTP_TIMEOUT,
        )
        if resp.status_code != 200:
            logger.error(f"发送{self.platform_name}消息失败 {resp.text}, content: {log_content_preview(content)}")
        resp.raise_for_status()
        
        result = resp.json()
        if isinstance(result, dict) and result.get("code") not in (None, 0):
            logger.error(
                f"发送{self.platform_name}消息业务失败: code={result.get('code')}, msg={result.get('msg')}, content: {log_content_preview(content)}"
            )
            raise requests.HTTPError(
                f"{self.platform_name} send_message failed: code={result.get('code')}, msg={result.get('msg') or result.get('message')}",
                response=resp,
            )
        logger.info(f"成功发送{self.platform_name}消息: {result}")
        return result
