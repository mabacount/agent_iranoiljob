import json
import os
from typing import TYPE_CHECKING, Dict, Any, List
if TYPE_CHECKING:
    from playwright.sync_api import Page
from backend.config import SCHEMA_MAP_PATH

class SchemaInspector:
    """
    Scans the form on a CV page to extract all field selectors, labels, and dropdown choices.
    """
    @staticmethod
    def inspect_cv_form(page: "Page") -> Dict[str, Any]:
        inspector_js = """
        () => {
            const schema = {
                fields: {},
                select_options: {}
            };

            // Inspect all form controls
            const controls = document.querySelectorAll('input, select, textarea');
            controls.forEach((el, index) => {
                const name = el.getAttribute('name') || el.getAttribute('formcontrolname') || el.id || `field_${index}`;
                
                // Find label
                let label = '';
                if (el.id) {
                    const lEl = document.querySelector(`label[for="${el.id}"]`);
                    if (lEl) label = lEl.innerText.trim();
                }
                if (!label && el.closest('.form-group, .field, div')) {
                    const lEl = el.closest('.form-group, .field, div').querySelector('label');
                    if (lEl) label = lEl.innerText.trim();
                }
                if (!label) {
                    label = el.getAttribute('placeholder') || name;
                }

                // Determine robust selector
                let selector = '';
                if (el.getAttribute('formcontrolname')) {
                    selector = `[formcontrolname="${el.getAttribute('formcontrolname')}"]`;
                } else if (el.id) {
                    selector = `#${el.id}`;
                } else if (el.name) {
                    selector = `[name="${el.name}"]`;
                } else {
                    selector = `input, select, textarea:nth-of-type(${index + 1})`;
                }

                schema.fields[name] = {
                    label_fa: label,
                    selector: selector,
                    type: el.tagName.toLowerCase() === 'select' ? 'select' : (el.type || 'text'),
                    placeholder: el.getAttribute('placeholder') || ''
                };

                // Dropdown options
                if (el.tagName.toLowerCase() === 'select') {
                    const opts = [];
                    el.querySelectorAll('option').forEach(opt => {
                        opts.push({
                            value: opt.value,
                            text: opt.innerText.trim()
                        });
                    });
                    schema.select_options[name] = opts;
                }
            });

            return schema;
        }
        """
        try:
            schema_data = page.evaluate(inspector_js)
        except Exception as e:
            schema_data = {"fields": {}, "select_options": {}, "error": str(e)}

        os.makedirs(os.path.dirname(SCHEMA_MAP_PATH), exist_ok=True)
        with open(SCHEMA_MAP_PATH, "w", encoding="utf-8") as f:
            json.dump(schema_data, f, ensure_ascii=False, indent=2)

        return schema_data

    @staticmethod
    def load_cached_schema() -> Dict[str, Any]:
        if os.path.exists(SCHEMA_MAP_PATH):
            try:
                with open(SCHEMA_MAP_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if data.get("fields"):
                        return data
            except Exception:
                pass

        # Return default canonical IranOilJob schema
        return {
            "fields": {
                "fullName": {"label_fa": "نام و نام خانوادگی", "selector": "input[name='fullName']", "type": "text"},
                "mobile": {"label_fa": "شماره همراه (موبایل)", "selector": "input[name='mobile']", "type": "text"},
                "email": {"label_fa": "پست الکترونیکی (ایمیل)", "selector": "input[name='email']", "type": "text"},
                "degree": {"label_fa": "آخرین مقطع تحصیلی", "selector": "select[name='degree']", "type": "select"},
                "experience_years": {"label_fa": "سابقه کار (سال)", "selector": "input[name='experience']", "type": "number"},
                "occupationTitle": {"label_fa": "عنوان شغل تخصصی / درخواستی", "selector": "input[name='occupationTitle']", "type": "text"},
                "skills": {"label_fa": "مهارت‌های تخصصی و نرم‌افزارها", "selector": "textarea[name='skills']", "type": "textarea"},
                "stateCity": {"label_fa": "موقعیت سکونت (استان / شهر)", "selector": "input[name='location']", "type": "text"},
                "linkedin": {"label_fa": "نشانی صفحه لینکدین", "selector": "input[name='linkedin']", "type": "text"}
            },
            "select_options": {}
        }
