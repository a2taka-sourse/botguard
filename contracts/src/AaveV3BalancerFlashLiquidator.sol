// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title AaveV3BalancerFlashLiquidator (BotGuard Phase 4)
/// @notice Zero-custody, 0%-flashloan Aave v3 liquidator for Arbitrum One with strict key separation.
///         - `owner` (cold/hardware wallet): admin, pause, asset allowlists, executor rotation.
///         - `executor` (hot gas-only wallet, e.g. <= 0.02 ETH): can ONLY trigger `executeLiquidation`.
///         - `PROFIT_VAULT` (immutable cold wallet): receives 100% of liquidation profits atomically.
///         - Lightweight `HF < 1e18` pre-check reverts at ~35k gas on lost races (prevents $7 revert burns).
///         - Reverts atomically if post-swap net profit < `minProfit` (zero principal risk).

interface IERC20 {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 value) external returns (bool);
    function transfer(address to, uint256 value) external returns (bool);
}

interface IBalancerVault {
    function flashLoan(
        address recipient,
        address[] memory tokens,
        uint256[] memory amounts,
        bytes memory userData
    ) external;
}

interface IAaveV3Pool {
    function getUserAccountData(address user)
        external
        view
        returns (
            uint256 totalCollateralBase,
            uint256 totalDebtBase,
            uint256 availableBorrowsBase,
            uint256 currentLiquidationThreshold,
            uint256 ltv,
            uint256 healthFactor
        );

    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address user,
        uint256 debtToCover,
        bool receiveAToken
    ) external;
}

interface ISwapRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    struct ExactInputParams {
        bytes path;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut);
}

contract AaveV3BalancerFlashLiquidator {
    address public immutable BALANCER_VAULT;
    address public immutable AAVE_POOL;
    address public immutable UNISWAP_V3_ROUTER;
    address public immutable PROFIT_VAULT;

    address public owner;
    address public executor;
    bool public paused;
    uint256 private _inFlashLoan;

    mapping(address => bool) public allowedCollateral;
    mapping(address => bool) public allowedDebt;

    struct LiquidationParams {
        address collateralAsset;
        address debtAsset;
        address borrower;
        uint256 debtToCover;
        uint256 minProfit;
        uint256 deadline;
        uint24 directFee;
        bytes swapPath;
        bytes32 intentHash;
    }

    event LiquidationExecuted(
        address indexed borrower,
        address indexed collateralAsset,
        address indexed debtAsset,
        uint256 debtToCover,
        uint256 netProfit,
        bytes32 intentHash
    );
    event ExecutorUpdated(address indexed oldExecutor, address indexed newExecutor);
    event PausedUpdated(bool paused);
    event AssetAllowlistUpdated(address indexed asset, bool isCollateral, bool allowed);

    error OnlyOwner();
    error OnlyExecutor();
    error OnlyBalancerVault();
    error ContractPaused();
    error ReentrancyGuard();
    error ExpiredDeadline();
    error AssetNotAllowed();
    error PositionHealthy(uint256 healthFactor);
    error InsufficientProfit(uint256 actual, uint256 required);
    error SafeTransferFailed();
    error SafeApproveFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert OnlyOwner();
        _;
    }

    modifier onlyExecutor() {
        if (msg.sender != executor) revert OnlyExecutor();
        _;
    }

    constructor(
        address _balancerVault,
        address _aavePool,
        address _uniswapV3Router,
        address _profitVault,
        address _executor,
        address[] memory _initialCollaterals,
        address[] memory _initialDebts
    ) {
        require(
            _balancerVault != address(0) &&
            _aavePool != address(0) &&
            _uniswapV3Router != address(0) &&
            _profitVault != address(0) &&
            _executor != address(0),
            "zero addr"
        );
        BALANCER_VAULT = _balancerVault;
        AAVE_POOL = _aavePool;
        UNISWAP_V3_ROUTER = _uniswapV3Router;
        PROFIT_VAULT = _profitVault;
        owner = msg.sender;
        executor = _executor;

        for (uint256 i = 0; i < _initialCollaterals.length; i++) {
            allowedCollateral[_initialCollaterals[i]] = true;
            emit AssetAllowlistUpdated(_initialCollaterals[i], true, true);
        }
        for (uint256 i = 0; i < _initialDebts.length; i++) {
            allowedDebt[_initialDebts[i]] = true;
            emit AssetAllowlistUpdated(_initialDebts[i], false, true);
        }
    }

    /// @notice Entry point restricted to gas-only hot `executor`.
    function executeLiquidation(LiquidationParams calldata params) external onlyExecutor {
        if (paused) revert ContractPaused();
        if (_inFlashLoan != 0) revert ReentrancyGuard();
        if (block.timestamp > params.deadline) revert ExpiredDeadline();
        if (!allowedCollateral[params.collateralAsset] || !allowedDebt[params.debtAsset]) {
            revert AssetNotAllowed();
        }

        // Lightweight pre-check: abort cheaply (~35k gas) if already liquidated by a faster bot
        (, , , , , uint256 hf) = IAaveV3Pool(AAVE_POOL).getUserAccountData(params.borrower);
        if (hf >= 1e18) revert PositionHealthy(hf);

        address[] memory tokens = new address[](1);
        tokens[0] = params.debtAsset;
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = params.debtToCover;

        _inFlashLoan = 1;
        IBalancerVault(BALANCER_VAULT).flashLoan(address(this), tokens, amounts, abi.encode(params));
        _inFlashLoan = 0;
    }

    /// @notice Balancer V2 0%-fee flashloan callback.
    function receiveFlashLoan(
        address[] memory tokens,
        uint256[] memory amounts,
        uint256[] memory feeAmounts,
        bytes memory userData
    ) external {
        if (msg.sender != BALANCER_VAULT) revert OnlyBalancerVault();
        if (_inFlashLoan != 1) revert ReentrancyGuard();
        _inFlashLoan = 2;

        LiquidationParams memory p = abi.decode(userData, (LiquidationParams));
        address debtAsset = tokens[0];
        uint256 debtAmount = amounts[0];
        uint256 repayAmount = debtAmount + feeAmounts[0];

        _safeApprove(debtAsset, AAVE_POOL, debtAmount);
        IAaveV3Pool(AAVE_POOL).liquidationCall(
            p.collateralAsset,
            debtAsset,
            p.borrower,
            debtAmount,
            false
        );
        _safeApprove(debtAsset, AAVE_POOL, 0);

        if (p.collateralAsset != debtAsset) {
            uint256 colBal = IERC20(p.collateralAsset).balanceOf(address(this));
            _safeApprove(p.collateralAsset, UNISWAP_V3_ROUTER, colBal);
            if (p.swapPath.length == 0) {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInputSingle(
                    ISwapRouter.ExactInputSingleParams({
                        tokenIn: p.collateralAsset,
                        tokenOut: debtAsset,
                        fee: p.directFee,
                        recipient: address(this),
                        deadline: p.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repayAmount + p.minProfit,
                        sqrtPriceLimitX96: 0
                    })
                );
            } else {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInput(
                    ISwapRouter.ExactInputParams({
                        path: p.swapPath,
                        recipient: address(this),
                        deadline: p.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repayAmount + p.minProfit
                    })
                );
            }
            _safeApprove(p.collateralAsset, UNISWAP_V3_ROUTER, 0);
        }

        uint256 debtBal = IERC20(debtAsset).balanceOf(address(this));
        if (debtBal < repayAmount + p.minProfit) {
            uint256 actualProfit = debtBal > repayAmount ? debtBal - repayAmount : 0;
            revert InsufficientProfit(actualProfit, p.minProfit);
        }
        _safeTransfer(debtAsset, BALANCER_VAULT, repayAmount);

        uint256 netProfit = IERC20(debtAsset).balanceOf(address(this));
        if (netProfit > 0) {
            _safeTransfer(debtAsset, PROFIT_VAULT, netProfit);
        }

        emit LiquidationExecuted(
            p.borrower,
            p.collateralAsset,
            debtAsset,
            debtAmount,
            netProfit,
            p.intentHash
        );
    }

    function setExecutor(address newExecutor) external onlyOwner {
        require(newExecutor != address(0), "zero addr");
        emit ExecutorUpdated(executor, newExecutor);
        executor = newExecutor;
    }

    function setPaused(bool _paused) external onlyOwner {
        paused = _paused;
        emit PausedUpdated(_paused);
    }

    function setAssetAllowed(address asset, bool isCollateral, bool allowed) external onlyOwner {
        if (isCollateral) {
            allowedCollateral[asset] = allowed;
        } else {
            allowedDebt[asset] = allowed;
        }
        emit AssetAllowlistUpdated(asset, isCollateral, allowed);
    }

    function sweepStrayToVault(address token) external onlyOwner {
        uint256 bal = IERC20(token).balanceOf(address(this));
        if (bal > 0) {
            _safeTransfer(token, PROFIT_VAULT, bal);
        }
    }

    function _safeTransfer(address token, address to, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeTransferFailed();
    }

    function _safeApprove(address token, address spender, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeApproveFailed();
    }
}
