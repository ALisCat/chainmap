package com.example.web;

import com.example.entity.OrderVo;
import com.example.entity.WebVo;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;

/**
 * 有效 HTTP 方法推导样本，四种来源各一个方法：
 * declared / annotation / handler_name / unknown。
 */
@RestController
@RequestMapping("/order")
public class OrderController {

    /** declared：注解本身就是具体方法。 */
    @GetMapping("/get/{id}")
    public OrderVo get(Long id) {
        return null;
    }

    /** annotation：@RequestMapping 未写路径，但 method 参数给了真实方法。 */
    @RequestMapping(value = "/save", method = RequestMethod.POST)
    public WebVo save(WebVo vo) {
        return null;
    }

    /** handler_name：什么都没写，只能靠方法名前缀推断为读。 */
    @RequestMapping("/list")
    public OrderVo list() {
        return null;
    }

    /** unknown：方法名推不出读写，应保持 ANY，不硬猜。 */
    @RequestMapping("/greeting")
    public String greeting() {
        return "";
    }
}
