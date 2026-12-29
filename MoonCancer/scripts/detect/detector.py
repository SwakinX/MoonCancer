
import time, cv2, numpy as np, threading
from scripts.battle.fuse import fuse
from common.logger import get_logger, log_meta, log_dir
from scripts.detect.ocr import ocr, TargetPos
from common.image import IMG

from scripts.task.schedule import schedule
logger = get_logger('Detect')


from scripts.detect._support import coroutine
from scripts.detect.regions import ScreenKnowledgeMixin

def fix_dark_areas(img, threshold=30, noise_level=2):
    """为暗区域添加噪声，提高匹配精度，避免归一化导致的匹配失败"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mask = gray < threshold
    
    if not np.any(mask):
        return img
    result = img.copy()
    noise = np.random.randint(-noise_level, noise_level + 1, (*result.shape[:2], 3), dtype=np.int16)
    result[mask] = np.clip(result[mask].astype(np.int16) + noise[mask], 0, 255).astype(np.uint8)
    return result

class XDetectBase(ScreenKnowledgeMixin, metaclass=log_meta(logger)):
    """图像检测基础类

    提供游戏界面元素检测的基础功能，包括:
    - 图像匹配和比较
    - 界面状态识别
    - 数值读取
    - 异步变化检测"""

    tmpl = IMG.BASE.value
    grandduel = IMG.GRANDDUEL.value
    reisou = IMG.REISOU.value


    @property
    def screenshot(self):
        """截图函数：按当前线程上下文动态解析所属设备的控制实例（多开各自绑定）。

        必须是属性而非固定值：XDetect 的构造函数内即会调用截图，
        且设备重置后控制实例会更换，调用时解析才能保证始终指向本配置的模拟器。"""
        from scripts.task.context import current_device
        dev = current_device()
        ctrl = (getattr(dev, 'I', None) or dev) if dev is not None else None
        shot = getattr(ctrl, 'screenshot', None)
        if shot is None:
            def _no_device(*args, **kwargs):
                raise RuntimeError('screenshot: 当前线程上下文没有可用设备（device 未初始化）')
            return _no_device
        return shot

    def __init__(self):
        """构造时立即截取当前屏幕并记录时间戳"""
        self.snapshot()
        
    def snapshot(self):
        self.im = self.screenshot()
        self.ratio = self.im.shape[1]/1280
        if self.im.shape[1] != 1280 or self.im.shape[0] != 720:
            self.im = cv2.resize(self.im, (1280, 720), interpolation=cv2.INTER_AREA)
        self.time = time.time()
    def snapshotTest(self):
        """测试截图功能,记录截图时间戳"""
        s = time.time()
        self.snapshot()
        logger.info(f'Screenshot Time: {(time.time()-s)*1000:.1f}ms')

    def _is_solid_color(self, image, threshold=10):
        """检查图像是否为纯色
        Args:
            image: 输入图像
            threshold: 颜色差异的阈值，超过此值认为不是纯色
        Returns:
            bool: 如果是纯色返回True，否则返回False
        """
        if len(image.shape) == 3:
            return np.all(np.std(image, axis=(0, 1)) < threshold)
        else:
            return np.std(image) < threshold

    def _rect(self, rect):
        """将相对坐标(0~1)转换为实际像素坐标"""
        if all(v > 1 for v in rect): return map(lambda x: int(x/self.ratio), rect)
        h, w = self.im.shape[:2]
        return tuple(int(v * (w, h, w, h)[i]) for i, v in enumerate(rect))

    def _crop(self, rect, refresh = True):
        """裁剪指定区域图像或绝对像素"""
        if refresh: self.snapshot()
        x1, y1, x2, y2 = self._rect(rect)
        return self.im[y1:y2, x1:x2]
    
    def _loc(self, img, rect=(0, 0, 1, 1), refresh = True):
        """定位模板在图像中的位置
        如果画面是纯色，直接返回一个绝对失败的值
        """
        cropped = self._crop(rect, refresh)
        if self._is_solid_color(cropped):
            # 对于TM_SQDIFF_NORMED方法，1表示完全不匹配
            return (1.0, None, (100,100), None)
        cropped = fix_dark_areas(cropped)
        return cv2.minMaxLoc(
            cv2.matchTemplate(
                cropped,
                img[0],
                cv2.TM_SQDIFF_NORMED,
                mask=img[1]
            )
        )
    def _locs(self, img, rect=(0, 0, 1, 1), threshold=.05, refresh=True, fix=False):
        """查找模板在图像中的所有匹配位置，返回过滤后的位置
        fix: 暗区加噪（与 _loc 的单点匹配保持一致，默认关闭不影响既有调用）

        返回:
            tuple: (过滤后的匹配位置数组, 原始匹配结果数组)
        """
        cropped = self._crop(rect, refresh)
        if fix:
            cropped = fix_dark_areas(cropped)
        result = cv2.matchTemplate(
            cropped,
            img[0],
            cv2.TM_SQDIFF_NORMED,
            mask=img[1]
        )
        
        locations = np.where(result < threshold)
        matches = list(zip(*locations[::-1]))

        if not matches:
            return np.array([]), result

        matches = np.array(matches)
        scores = result[matches[:, 1], matches[:, 0]]
        order = scores.argsort()
        matches = matches[order]

        # 使用非极大值抑制过滤重复匹配
        keep = []
        while matches.size > 0:
            keep.append(matches[0])

            distances = np.sqrt(np.sum((matches - matches[0])**2, axis=1))

            # 移除距离小于模板尺寸一半的匹配
            min_dist = min(img[0].shape[:2]) // 2
            matches = matches[distances > min_dist]
        
        return np.array(keep), result

    def _findAllMatches(self, img, rect=(0, 0, 1, 1), threshold=.05, pos=TargetPos.MID, refresh=True):
        """查找模板在图像中的所有匹配位置，返回指定类型的坐标点

        返回:
            list: 匹配位置的坐标列表，格式为[(x, y), ...]
        """
        matches = []
        template_h, template_w = img[0].shape[:2]
        x1, y1, _, _ = self._rect(rect)

        locations, _ = self._locs(img, rect, threshold, refresh)

        for pt in locations:
            actual_x = x1 + pt[0]
            actual_y = y1 + pt[1]

            rect = np.array([
                [actual_x, actual_y],  # 左上角
                [actual_x + template_w, actual_y],  # 右上角
                [actual_x + template_w, actual_y + template_h],  # 右下角
                [actual_x, actual_y + template_h]  # 左下角
            ])

            x, y = TargetPos.getXY(rect, pos)

            # 转换为实际屏幕坐标
            matches.append([int(x * self.ratio), int(y * self.ratio)])

        return matches

    def _absPos(self, loc, shape, rect=(0, 0, 1, 1)):
        x1, y1, _, _ = self._rect(rect)
        return (int((x1 + loc[0] + shape[1] // 2) * self.ratio), 
                int((y1 + loc[1] + shape[0] // 2) * self.ratio))
    
    def _compare(self, img, rect=(0, 0, 1, 1), threshold=.05, refresh=True):
        """比较图像是否匹配（refresh=False 复用本实例已有帧，供同帧多子检测）"""
        return threshold > self._loc(img, rect, refresh)[0]

    def _select(self, imgs: tuple, rect=(0, 0, 1, 1), threshold=.05, matches=1, refresh = True):
        """从多个模板中选择最佳匹配"""
        match_values = []
        for i, template in enumerate(imgs):
            min_val, _, min_loc, _ = self._loc(template, rect, refresh)
            if min_val < threshold:
                match_values.append((i, min_val, min_loc))
        if len(match_values) < matches:
            return False
        min_match = min(match_values, key=lambda m: m[1])
        return self._absPos(min_match[2], imgs[min_match[0]][0].shape, rect)

    def _locMultiScaleIterative(self, img, rect=(0, 0, 1, 1), scale_range=(0.4, 1.3), initial_step=0.1, min_step=0.01, threshold=0.05):
        """
        多尺度模板匹配方法（迭代版本，步长递减）
        """
        x1, y1, x2, y2 = self._rect(rect)
        h, w = y2 - y1, x2 - x1
        t_h, t_w = img[0].shape[:2]
        
        min_scale, max_scale = scale_range

        if min_scale <= 0:
            min_scale = 0.1
        if max_scale <= min_scale:
            return logger.warning("max_scale must biger than min_scale")
        
        # 预计算有效尺度范围，避免重复计算
        max_possible_scale = min(w / t_w, h / t_h, max_scale)
        min_possible_scale = max(min_scale, 5 / t_w, 5 / t_h)
        
        if max_possible_scale < min_possible_scale:
            return logger.debug("无有效尺度范围")
        
        current_min_scale = min_possible_scale
        current_max_scale = max_possible_scale
        current_step = initial_step
        
        best_min_val = float('inf')
        best_min_loc = None
        best_scale = None
        iteration_count = 0

        while current_step >= min_step and iteration_count < 20:  # 添加迭代次数限制
            iteration_count += 1
            logger.debug(f"迭代 {iteration_count}: 范围[{current_min_scale:.3f}-{current_max_scale:.3f}], 步长:{current_step:.3f}")
            
            found_better = False

            # 优化：从大到小搜索，优先匹配较大尺度
            scales = np.arange(current_max_scale, current_min_scale - current_step, -current_step)

            for scale in scales:
                # 边界检查已预计算，此处只需基本验证
                if scale < min_possible_scale or scale > max_possible_scale:
                    continue

                scaled_w = int(t_w * scale)
                scaled_h = int(t_h * scale)

                if scaled_w < 5 or scaled_h < 5 or scaled_w > w or scaled_h > h:
                    continue

                # 模板匹配操作（异常处理外移）
                min_val, min_loc = self._matchTemplateAtScale(rect, img, scale)

                if min_val is None:
                    continue

                # 如果找到满足阈值的匹配，直接返回（从大到小搜索的优势）
                if min_val < threshold:
                    logger.debug(f"找到匹配: 尺度 {scale:.3f}, 差值 {min_val:.6f}")
                    return (min_val, 0, min_loc, (0, 0), scale)

                if min_val < best_min_val:
                    best_min_val = min_val
                    best_min_loc = min_loc
                    best_scale = scale
                    found_better = True
            
            if best_scale is None:
                return logger.debug("未找到任何匹配")
                
            # 优化收敛条件：如果没有找到更好匹配或改进很小，提前退出
            if not found_better:
                logger.debug(f"收敛: 最佳尺度 {best_scale:.3f}, 差值 {best_min_val:.6f}")
                break

            # 更新搜索范围和步长（优化步长递减策略）
            search_range = min(current_step, (current_max_scale - current_min_scale) / 2)
            current_min_scale = max(min_possible_scale, best_scale - search_range)
            current_max_scale = min(max_possible_scale, best_scale + search_range)
            
            # 更平滑的步长递减
            current_step = max(min_step, (current_max_scale - current_min_scale) / 4)

        if best_min_val < threshold:
            logger.debug(f"最终匹配: 尺度 {best_scale:.3f}, 差值 {best_min_val:.6f}")
            return (best_min_val, 0, best_min_loc, (0, 0), best_scale)
        elif best_scale is not None:
            logger.debug(f"最佳匹配: 尺度 {best_scale:.3f}, 差值 {best_min_val:.6f} (未达阈值)")
        
        return None

    def _matchTemplateAtScale(self, rect, img, scale):
        """
        在指定尺度下执行模板匹配操作
        
        返回: (min_val, min_loc) 或 (None, None) 如果匹配失败
        """
        try:
            t_h, t_w = img[0].shape[:2]
            scaled_w = int(t_w * scale)
            scaled_h = int(t_h * scale)

            resized_template = cv2.resize(img[0], (scaled_w, scaled_h),
                                        interpolation=cv2.INTER_AREA)

            resized_mask = None
            if img[1] is not None:
                resized_mask = cv2.resize(img[1], (scaled_w, scaled_h),
                                        interpolation=cv2.INTER_AREA)

            min_val, max_val, min_loc, max_loc =  self._loc([resized_template,resized_mask], rect)

            if not np.isfinite(min_val):
                logger.warning(f"尺度 {scale} 匹配结果为无穷大")
                return None, None
                
            logger.debug(f"尺度 {scale:.3f}: 差值 = {min_val:.6f}")
            return min_val, min_loc
            
        except Exception as e:
            logger.warning(f"尺度 {scale} 匹配失败: {e}")
            return None, None

    def _find(self, img, rect=(0, 0, 1, 1), threshold=.05, multi_scale=False,
            scale_range=(0.4, 1.4), initial_step=0.1, min_step=0.001, refresh=True):
        """
        查找模板在图像中的中心位置

        返回:
            匹配位置的坐标或False
        """
        if multi_scale:
            # 使用多尺度匹配（选择迭代版本避免递归深度问题）
            result = self._locMultiScaleIterative(
                img, rect, scale_range, initial_step, min_step, threshold
            )
            if result is None:
                return False
                
            min_val, _, min_loc, _, scale = result
            logger.debug(f"多尺度匹配成功: 尺度 {scale:.2f}, 置信度 {1-min_val:.4f}")

            t_h, t_w = img[0].shape[:2]
            scaled_h = int(t_h * scale)
            scaled_w = int(t_w * scale)
            # 返回中心点坐标
            return self._absPos(min_loc, (scaled_h, scaled_w), rect)
        else:
            min_val, _, min_loc, _ = self._loc(img, rect, refresh)
            if min_val >= threshold:
                return False
            return self._absPos(min_loc, img[0].shape, rect)

    def _ocrInt(self, rect, refresh=True, padding=0):return ocr.ocrInt(self._crop(rect, refresh), padding = padding)
    def _ocrAllInt(self, rect, padding=20):return ocr.ocrAllInt(self._crop(rect), padding = padding)
    def _ocrText(self, rect, refresh=True, padding=20):return ocr.ocrText(self._crop(rect, refresh), padding = padding)
    def _ocrSingleText(self, rect, refresh=True, padding=10):return ocr.ocrSingleText(self._crop(rect, refresh), padding = padding)
    def _ocrCoordinate(self, rect, refresh=True, padding=20):return ocr.ocrCoordinate(self._crop(rect, refresh), padding = padding)
    def _findTexts(self, texts, rect=(0, 0, 1, 1)):
        res = self._ocrText(rect)
        return any(res.__contains__(text) for text in texts)
    def _findSingleTexts(self, texts, rect=(0, 0, 1, 1)):
        res = self._ocrSingleText(rect)
        return any(res.__contains__(text) for text in texts)

    def _count(self, img, rect=(0, 0, 1, 1), threshold=.1):
        """统计图像中匹配模板的数量"""
        cropped = self._crop(rect)
        match_result = cv2.matchTemplate(
            cropped,
            img[0],
            cv2.TM_SQDIFF_NORMED,
            mask=img[1]
        )
        binary_result = (match_result < threshold).astype(np.uint8)
        num_labels = cv2.connectedComponents(binary_result)[0]
        return num_labels - 1

    @coroutine
    def _asyncImageChange(self, rect, threshold=.05):
        """异步检测图像变化(协程)"""
        img = self._crop(rect)
        detect = yield None
        while True:
            tmp = detect._crop(rect)
            detect = yield threshold < cv2.matchTemplate(
                img, tmp, cv2.TM_SQDIFF_NORMED
            )[0][0]
            img = tmp

    @coroutine
    def _asyncImageStable(self, rect, threshold=.05, stable_frames=3):
        """异步检测画面静止(协程)

        检测指定区域画面是否静止，用于等待动画结束。
        当连续多帧画面变化小于阈值时，认为画面已静止。

        参数:
            rect: 检测区域 (x1, y1, x2, y2) 相对坐标 0~1
            threshold: 变化阈值，默认0.05 (5%)
            stable_frames: 连续静止帧数，默认3帧

        用法:
            stable = detect._asyncImageStable((0.4, 0.4, 0.6, 0.6))
            next(stable)  # 初始化
            while not stable.send(detect):
                time.sleep(0.1)
            # 画面已静止
        """
        img = self._crop(rect)
        consecutive_stable = 0
        while True:
            # 接收外部传入的 detect 对象
            detect = yield consecutive_stable >= stable_frames
            if detect is None:
                continue
            tmp = detect._crop(rect)

            # 检查是否为纯色区域，纯色区域直接认为不稳定
            if detect._is_solid_color(tmp):
                consecutive_stable = 0
                img = tmp
                continue

            diff = cv2.matchTemplate(img, tmp, cv2.TM_SQDIFF_NORMED)[0][0]

            # 处理数值异常（如inf, nan）
            if not np.isfinite(diff):
                consecutive_stable = 0
                img = tmp
                continue

            is_stable = diff < threshold

            if is_stable:
                consecutive_stable += 1
            else:
                consecutive_stable = 0

            img = tmp

    def _isListBegin(self, pos, threshold =.05, refresh=True):
        """检测列表是否到达顶部，pos为相对坐标(0~1)"""
        return self._loc(self.tmpl.LISTBARINV, pos, refresh)[0] < threshold

    def _isListEnd(self, pos, threshold=.1, refresh=True):
        """检测列表是否到达底部，pos为相对坐标(0~1)"""
        return self._loc(self.tmpl.LISTBAR, pos, refresh)[0] < threshold

    def save(self, name='Screenshot', rect=(0, 0, 1, 1), appendTime=True, refresh=True):
        """保存当前截图"""
        if appendTime:
            timestamp = time.strftime("%Y-%m-%d_%H.%M.%S", time.localtime(self.time))
            milliseconds = round(self.time * 1000) % 1000
            filename = f"{log_dir}/{name}_{timestamp}.{milliseconds:03d}.png"
        else:
            filename = f"{log_dir}/{name}.png"

        success = cv2.imwrite(
            filename,
            self._crop(rect, refresh),
            [cv2.IMWRITE_PNG_COMPRESSION, 9]
        )

        return filename if success else None

    def show(self, preview=None):
        """显示当前截图（preview 由 view 层注入：open_image_preview 回调）

        按S键可保存截图，鼠标左键点击记录坐标
        +/- 放大缩小显示，R 重置缩放
        """
        window_name = 'Screenshot - 右键拾取坐标 · 左键拖动平移 · S保存 · 滚轮缩放 · R重置 · Esc关闭'

        def on_click(x, y):
            rel_x = x / self.im.shape[1]
            rel_y = y / self.im.shape[0]
            logger.info(f'Click pixel: ({x}, {y}), relative: ({rel_x:.4f}, {rel_y:.4f})')

        # opencv-python-headless（rapidocr 新版依赖）无 highgui，cv2.imshow 不可用，
        # 改用 Qt 预览组件（独立非模态窗口，不阻塞脚本与界面）
        try:
            if preview is None:
                raise RuntimeError('preview 回调未注入（view 层经 show(preview=...) 传入）')
            preview(self.im, title=window_name,
                    on_save=lambda: self.save(refresh=False),
                    on_refresh=lambda: (self.snapshot(), self.im)[-1],
                    on_click=on_click)
        except Exception as e:
            logger.warning(f'Preview dialog failed, fallback to save file: {e}')
            self.save(refresh=False)

    def drawPositionGroups(self, positions, groups, range=0.05, colors=None, preview=None):
        """在图像上标记出坐标点分组结果
        
        参数:
            positions: 坐标元组列表，如[(x1,y1), (x2,y2), ...]
            groups: 分组结果元组，如(0,1,0,2,1)
            range: 标记范围比例，默认0.05表示在坐标点周围5%范围内标记
            colors: 可选的颜色列表，每个分组使用不同颜色
            
        返回:
            np.ndarray: 标记后的图像
        """
        img_draw = self.im.copy()

        # 默认颜色列表（BGR格式）
        if colors is None:
            colors = [
                (0, 255, 0),    # 绿色
                (255, 0, 0),    # 蓝色
                (0, 0, 255),    # 红色
                (255, 255, 0),  # 青色
                (255, 0, 255),  # 紫色
                (0, 255, 255),  # 黄色
            ]

        max_group = max(groups) if groups else 0
        while len(colors) <= max_group:
            colors.append((
                np.random.randint(0, 256),
                np.random.randint(0, 256),
                np.random.randint(0, 256)
            ))

        for (x, y), group in zip(positions, groups):
            x_abs = int(x * self.im.shape[1])
            y_abs = int(y * self.im.shape[0])

            w = int(self.im.shape[1] * range)
            h = int(self.im.shape[0] * range)

            x1 = max(0, x_abs - w//2)
            y1 = max(0, y_abs - h//2)
            x2 = min(self.im.shape[1], x_abs + w//2)
            y2 = min(self.im.shape[0], y_abs + h//2)

            cv2.rectangle(img_draw, (x1, y1), (x2, y2), colors[group], 2)

            cv2.putText(img_draw, str(group), (x1, y1-5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, colors[group], 1)
        # highgui 不可用（headless 构建），预览走 Qt 组件（preview 由 view 层注入）
        if preview is not None:
            try:
                preview(img_draw, title='Position Groups')
            except Exception as e:
                logger.warning(f'Preview dialog failed: {e}')
        return img_draw

    def comparePositions(self, positions, range=0.05, threshold=0.05):
        """比较多个坐标点周围图像的相似度
        
        参数:
            positions: 坐标元组列表，如[(x1,y1), (x2,y2), ...]
            range: 截图范围比例，默认0.05表示在坐标点周围5%范围内截图
            threshold: 图像相似度阈值，默认0.05
        
        返回:
            tuple: 相似度分组结果，如(0,1,0,2,1)表示第1、3点相似，
                第2、5点相似，第4点独立
        """
        crops = []
        for x, y in positions:
            x_abs = int(x * self.im.shape[1])
            y_abs = int(y * self.im.shape[0])
            w = int(self.im.shape[1] * range)
            h = int(self.im.shape[0] * range)
            x1 = max(0, x_abs - w//2)
            y1 = max(0, y_abs - h//2)
            x2 = min(self.im.shape[1], x_abs + w//2)
            y2 = min(self.im.shape[0], y_abs + h//2)
            crops.append(self.im[y1:y2, x1:x2])

        groups = []
        result = []
        for i, crop in enumerate(crops):
            found = False
            for j, group in enumerate(groups):
                for ref_crop in group:
                    diff = cv2.matchTemplate(crop, ref_crop, cv2.TM_SQDIFF_NORMED)[0][0]
                    logger.debug(f"i: {i}, j: {j}, diff: {diff}")
                    if diff < threshold:
                        groups[j].append(crop)
                        result.append(j)
                        found = True
                        break
                if found:
                    break
            if not found:
                groups.append([crop])
                result.append(len(groups)-1)
        return result
    
    def findTargetOnMap(self, target_img, rect=(0,0,1,1), threshold=0.1, max_radius=3, multi_scale=False, 
            scale_range=(0.4, 1.4), initial_step=0.1, min_step=0.001):
        """在平面地图上查找特定目标，优先搜索附近区域
        
        参数:
            target_img: 目标图像
            rect: 搜索区域，默认为整个屏幕
            threshold: 匹配阈值，默认0.1
            max_radius: 最大搜索半径，默认3（表示从当前位置开始，最多向外扩展3圈）
            
        返回:
            tuple: (x, y)目标坐标，如果没找到返回None
        """
        from scripts.task.context import current_device
        def find_target():
            return self._find(target_img, rect, threshold, multi_scale,scale_range, initial_step, min_step)
        def target_found(result):
            h, w = self.im.shape[0] * self.ratio, self.im.shape[1] * self.ratio
            if result[1] > 0.67 * h:
                current_device().swipe((0.5,0.5),(0.5,0.3))
                return find_target()
            if result[0] < 0.15 * w:
                current_device().swipe((0.5,0.5),(0.7,0.5))
                return find_target()
            return result
        if result := find_target():
            return target_found(result)
        #TODO :每次滑动识别一次，等画面稳定后再搜索
        # 螺旋搜索算法
        directions = [(1, 0), (0, 1), (-1, 0), (0, -1)]  # 右、下、左、上
        step_size = 0.35  # 每次移动的步长（相对坐标）
        center_x, center_y = 0.5, 0.5  # 获取当前屏幕中心位置（相对坐标）

        current_radius = 0
        steps_in_direction = 1
        direction_index = 0

        while current_radius <= max_radius:
            dx, dy = directions[direction_index]

            for _ in range(steps_in_direction):
                new_x = center_x + dx * step_size
                new_y = center_y + dy * step_size

                if not (0 <= new_x <= 1 and 0 <= new_y <= 1):
                    break

                current_device().swipe((center_x, center_y), (new_x, new_y))
                schedule.sleep(0.3)

            if result := find_target():
                return target_found(result)

            # 每两次改变方向后增加步数（形成螺旋）
            if direction_index % 2 == 1:
                steps_in_direction += 1

            direction_index = (direction_index + 1) % 4
            current_radius += 1
        return None


class DetectBase(XDetectBase):
    """带熔断机制的检测基础类"""
    
    def __init__(self, anteLatency=0, postLatency=0):
        """初始化带延迟的检测实例
        
        参数:
            anteLatency: 操作前延迟(秒)
            postLatency: 操作后延迟(秒)
        """
        schedule.sleep(anteLatency)
        super().__init__()
        fuse.increase()
        schedule.sleep(postLatency)

    def _compare(self, *args, **kwargs):
        """带熔断重置的图像比较"""
        return super()._compare(*args, **kwargs) and fuse.reset(self)

    def _find(self, *args, **kwargs):
        """带熔断重置的模板查找（含未命中即复位：_find 系多用于轮询等待界面
        出现，等待期是预期状态，不累积熔断计数——与 _compare 的命中才复位不同）"""
        if (t := super()._find(*args, **kwargs)) is not None:
            fuse.reset(self)
        return t

    @coroutine
    def _asyncImageChange(self, *args, **kwargs):
        """带熔断重置的异步图像变化检测"""
        inner = super()._asyncImageChange(*args, **kwargs)
        p = yield None
        while True:
            if t := inner.send(p):
                fuse.reset(self)
            p = yield t

class XDetectCN(DetectBase):
    tmpl=IMG.BASE.IMG_CN.value

class XDetectJP(DetectBase):
    """日本服务器特定检测逻辑"""

    tmpl = IMG.BASE.IMG_JP.value
    def getTurn(self):
        """获取当前回合阶段"""
        return int(res) if (res:= self._ocrInt((0.687, 0.115, 0.702, 0.154))) else None
    def getCurrentAP(self):
        """获取当前AP值和上限，返回 (当前AP, AP上限)；仅 OCR 区域坐标与基类不同"""
        if not self.isMenu(): return None
        return self._parseAPText(self._ocrSingleText((0.168, 0.915, 0.25, 0.955)))
    def getServantCount(self):
        text = self._ocrSingleText((0.03, 0.72, 0.95, 0.765))
        if not text:
            return -1   # OCR 失败（空串/低置信）：未知，避免误判为 0 骑
        return min(text.count('L'), 6)


from scripts.detect.defs import DefsError, apply_defs  # noqa: E402
try:
    apply_defs(XDetectJP, region='JP')  # JP 声明覆盖挂区域子类（同名优先）；无覆盖文件时为空挂载
except DefsError as e:
    logger.warning(f'识别声明未加载（等待资源同步）: {e}')
class _XDetectMeta(type):
    @property
    def cache(cls):
        """当前线程最近一次创建的检测实例；线程未创建过时退回全局最近实例。

        按线程隔离，避免 guardian/skip_monitor 与主循环并发创建时互相覆盖，
        导致某线程拿到另一线程对应另一时刻画面的实例。"""
        inst = getattr(XDetect._local, 'cache', None)
        return inst if inst is not None else XDetect._last

class XDetect(metaclass=_XDetectMeta):
    """检测类工厂，根据当前上下文配置的区域自动选择对应的检测实现"""
    provider = {
        'CN': XDetectCN,
        'JP': XDetectJP,
        # 'NA': XDetectNA,
        # 'TW': XDetectTW
    }
    _local = threading.local()
    _last = None

    def __new__(cls, *args, cfg=None, **kwargs):
        # 多开：按当前线程上下文的配置选择区域实现；
        # 截图函数由 XDetectBase.screenshot 属性在调用时按上下文解析
        if cfg is None:
            # 未显式注入配置时回退全局代理（任务线程转发上下文配置，主线程用 UI 配置）
            from common.config import cfg as cfg_proxy
            cfg = cfg_proxy
        impl = cls.provider.get(cfg.region.value, XDetectCN)
        inst = impl(*args, **kwargs)
        cls._local.cache = inst
        XDetect._last = inst
        return inst


