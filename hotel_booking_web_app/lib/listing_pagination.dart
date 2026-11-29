import 'package:flutter/material.dart';

class ListingPagination extends StatelessWidget {
  const ListingPagination({
    required this.totalItems,
    required this.currentPage,
    required this.itemLabel,
    required this.onPageChanged,
    super.key,
  });

  static const itemsPerPage = 5;

  final int totalItems;
  final int currentPage;
  final String itemLabel;
  final ValueChanged<int> onPageChanged;

  @override
  Widget build(BuildContext context) {
    final pageCount = (totalItems / itemsPerPage).ceil();
    if (totalItems <= 0) return const SizedBox.shrink();
    final firstItem = currentPage * itemsPerPage + 1;
    final lastItem = (firstItem + itemsPerPage - 1).clamp(0, totalItems);

    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        runSpacing: 10,
        spacing: 12,
        children: [
          Text(
            'Showing $firstItem–$lastItem of $totalItems $itemLabel',
            style: const TextStyle(color: Color(0xFF71868C), fontSize: 13),
          ),
          Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              IconButton(
                tooltip: 'Previous page',
                onPressed: currentPage == 0
                    ? null
                    : () => onPageChanged(currentPage - 1),
                icon: const Icon(Icons.chevron_left_rounded),
              ),
              for (var page = 0; page < pageCount; page++)
                Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 2),
                  child: TextButton(
                    onPressed: () => onPageChanged(page),
                    style: TextButton.styleFrom(
                      foregroundColor: currentPage == page
                          ? Colors.white
                          : const Color(0xFF17607A),
                      backgroundColor: currentPage == page
                          ? const Color(0xFF17607A)
                          : Colors.transparent,
                      minimumSize: const Size(40, 40),
                      padding: EdgeInsets.zero,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(8),
                      ),
                    ),
                    child: Text('${page + 1}'),
                  ),
                ),
              IconButton(
                tooltip: 'Next page',
                onPressed: currentPage >= pageCount - 1
                    ? null
                    : () => onPageChanged(currentPage + 1),
                icon: const Icon(Icons.chevron_right_rounded),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
